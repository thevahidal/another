//! Dates, UUIDs and decimals, read and written exactly as Python does.

use std::fmt::Write;

/// Days since 1970-01-01, in the calendar Python uses for every date.
const fn days_from_civil(year: i64, month: i64, day: i64) -> i64 {
    let year = if month <= 2 { year - 1 } else { year };
    let era = year.div_euclid(400);
    let year_of_era = year - era * 400;
    let day_of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let days = days + 719_468;
    let era = days.div_euclid(146_097);
    let day_of_era = days - era * 146_097;
    let year_of_era =
        (day_of_era - day_of_era / 1460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let shifted_month = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * shifted_month + 2) / 5 + 1;
    let month = (shifted_month + 2) % 12 + 1;
    (year_of_era + era * 400 + i64::from(month <= 2), month, day)
}

/// Python's `date.min` and `date.max`.
pub const FIRST_DAY: i64 = days_from_civil(1, 1, 1);
pub const LAST_DAY: i64 = days_from_civil(9999, 12, 31);
pub const MICROS_PER_DAY: i64 = 86_400_000_000;

fn number(text: &str) -> Option<i64> {
    let is_digits = !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_digit());
    is_digits.then(|| text.parse().ok())?
}

/// `YYYY-MM-DD`, as `date.fromisoformat` reads it.
pub fn parse_date(text: &str) -> Option<i64> {
    let bytes = text.as_bytes();
    if bytes.len() != 10 || bytes[4] != b'-' || bytes[7] != b'-' {
        return None;
    }
    let (year, month, day) = (
        number(&text[..4])?,
        number(&text[5..7])?,
        number(&text[8..])?,
    );
    let days = days_from_civil(year, month, day);
    let is_real = (1..=12).contains(&month) && civil_from_days(days) == (year, month, day);
    (is_real && year >= 1).then_some(days)
}

pub fn write_date(output: &mut String, days: i64) {
    let (year, month, day) = civil_from_days(days);
    write!(output, "{year:04}-{month:02}-{day:02}").expect("a string takes any text");
}

/// An aware ISO 8601 time like `2026-03-15T10:00:00.5+01:00`, as microseconds in UTC.
pub fn parse_datetime(text: &str) -> Option<i64> {
    let date = parse_date(text.get(..10)?)?;
    let rest = text[10..].strip_prefix(['T', ' '])?;
    let (time, offset) = match rest.strip_suffix('Z') {
        Some(time) => (time, 0),
        None => {
            let split = rest.len().checked_sub(6)?;
            let (time, offset) = rest.split_at_checked(split)?;
            let sign = match offset.as_bytes()[0] {
                b'+' => 1,
                b'-' => -1,
                _ => return None,
            };
            let (hours, minutes) = offset[1..].split_once(':')?;
            let (hours, minutes) = (two_digits(hours, 23)?, two_digits(minutes, 59)?);
            (time, sign * (hours * 60 + minutes) * 60_000_000)
        }
    };
    let (clock, fraction) = time.split_once('.').unwrap_or((time, ""));
    let mut parts = clock.split(':');
    let hours = two_digits(parts.next()?, 23)?;
    let minutes = two_digits(parts.next()?, 59)?;
    let seconds = parts
        .next()
        .map_or(Some(0), |seconds| two_digits(seconds, 59))?;
    let has_seconds = clock.len() == 8;
    if parts.next().is_some() || (!fraction.is_empty() || time.contains('.')) && !has_seconds {
        return None;
    }
    let micros = match fraction.len() {
        0 if !time.contains('.') => 0,
        1..=6 => number(fraction)? * 10_i64.pow(6 - fraction.len() as u32),
        _ => return None,
    };
    let local =
        date * MICROS_PER_DAY + ((hours * 60 + minutes) * 60 + seconds) * 1_000_000 + micros;
    let utc = local - offset;
    (FIRST_DAY * MICROS_PER_DAY..(LAST_DAY + 1) * MICROS_PER_DAY)
        .contains(&utc)
        .then_some(utc)
}

fn two_digits(text: &str, max: i64) -> Option<i64> {
    number(text).filter(|value| text.len() == 2 && *value <= max)
}

/// Like `datetime.isoformat()` in UTC, with `Z`: `2026-03-15T10:00:00Z`.
pub fn write_datetime(output: &mut String, micros: i64) {
    write_date(output, micros.div_euclid(MICROS_PER_DAY));
    let of_day = micros.rem_euclid(MICROS_PER_DAY);
    let (seconds, fraction) = (of_day / 1_000_000, of_day % 1_000_000);
    let (hours, minutes, seconds) = (seconds / 3600, seconds / 60 % 60, seconds % 60);
    write!(output, "T{hours:02}:{minutes:02}:{seconds:02}").expect("a string takes any text");
    if fraction != 0 {
        write!(output, ".{fraction:06}").expect("a string takes any text");
    }
    output.push('Z');
}

/// 32 hex digits, with or without the four hyphens.
pub fn parse_uuid(text: &str) -> Option<[u8; 16]> {
    let hex: String = match text.len() {
        32 => text.to_owned(),
        36 if [8, 13, 18, 23]
            .iter()
            .all(|&at| text.as_bytes()[at] == b'-') =>
        {
            text.split('-').collect()
        }
        _ => return None,
    };
    if hex.len() != 32 || !hex.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return None;
    }
    let mut bytes = [0; 16];
    for (index, byte) in bytes.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&hex[2 * index..2 * index + 2], 16).ok()?;
    }
    Some(bytes)
}

pub fn write_uuid(output: &mut String, bytes: &[u8; 16]) {
    for (index, byte) in bytes.iter().enumerate() {
        if [4, 6, 8, 10].contains(&index) {
            output.push('-');
        }
        write!(output, "{byte:02x}").expect("a string takes any text");
    }
}

/// A decimal as Python's `Decimal` keeps it: `coefficient * 10 ** exponent`.
#[derive(Debug, PartialEq)]
pub struct Decimal {
    pub negative: bool,
    /// Without leading zeros, and `"0"` for zero.
    pub coefficient: String,
    pub exponent: i64,
}

/// Larger exponents fit neither Postgres nor the text limit of a request.
const MAX_EXPONENT: i64 = 1_000_000;

impl Decimal {
    /// `Decimal(text)`, without NaN, infinity, spaces or underscores.
    pub fn parse(text: &str) -> Option<Decimal> {
        let (negative, text) = match text.as_bytes().first()? {
            b'-' => (true, &text[1..]),
            b'+' => (false, &text[1..]),
            _ => (false, text),
        };
        let (mantissa, exponent) = match text.find(['e', 'E']) {
            Some(at) => {
                let exponent = &text[at + 1..];
                let digits = exponent.strip_prefix(['+', '-']).unwrap_or(exponent);
                number(digits)?;
                let exponent: i64 = exponent.parse().ok()?;
                (&text[..at], exponent)
            }
            None => (text, 0),
        };
        let (whole, fraction) = mantissa.split_once('.').unwrap_or((mantissa, ""));
        let is_valid = [whole, fraction]
            .iter()
            .all(|part| part.bytes().all(|byte| byte.is_ascii_digit()))
            && !(whole.is_empty() && fraction.is_empty());
        if !is_valid || exponent.abs() > MAX_EXPONENT {
            return None;
        }
        Some(Decimal::new(
            negative,
            &format!("{whole}{fraction}"),
            exponent - fraction.len() as i64,
        ))
    }

    fn new(negative: bool, digits: &str, exponent: i64) -> Decimal {
        let coefficient = digits.trim_start_matches('0');
        let coefficient = if coefficient.is_empty() {
            "0"
        } else {
            coefficient
        };
        Decimal {
            negative,
            coefficient: coefficient.to_owned(),
            exponent,
        }
    }

    /// As `str(Decimal)`.
    pub fn write(&self, output: &mut String) {
        let digits = self.coefficient.len() as i64;
        let left_digits = self.exponent + digits;
        let point = if self.exponent <= 0 && left_digits > -6 {
            left_digits
        } else {
            1
        };
        if self.negative {
            output.push('-');
        }
        if point <= 0 {
            output.push_str("0.");
            output.extend(std::iter::repeat_n('0', -point as usize));
            output.push_str(&self.coefficient);
        } else if point >= digits {
            output.push_str(&self.coefficient);
            output.extend(std::iter::repeat_n('0', (point - digits) as usize));
        } else {
            let (whole, fraction) = self.coefficient.split_at(point as usize);
            write!(output, "{whole}.{fraction}").expect("a string takes any text");
        }
        if left_digits != point {
            write!(output, "E{:+}", left_digits - point).expect("a string takes any text");
        }
    }

    /// Equal values are equal however they are written, as `1.0 == 1.00` in Python.
    pub fn same_value(&self, other: &Decimal) -> bool {
        let normal = |decimal: &Decimal| {
            let trimmed = decimal.coefficient.trim_end_matches('0');
            let exponent = decimal.exponent + (decimal.coefficient.len() - trimmed.len()) as i64;
            (
                trimmed.is_empty(),
                decimal.negative,
                trimmed.to_owned(),
                exponent,
            )
        };
        let (left, right) = (normal(self), normal(other));
        (left.0 && right.0) || left == right
    }

    pub fn is_zero(&self) -> bool {
        self.coefficient == "0"
    }

    /// Postgres's binary `numeric`: base 10000 digits, the weight of the first, and the scale.
    pub fn to_postgres(&self, output: &mut Vec<u8>) -> Option<()> {
        // Postgres keeps up to 131072 digits before the point and 16383 after it.
        let scale = (-self.exponent).max(0);
        if scale > 16_383 || self.exponent + self.coefficient.len() as i64 > 131_072 {
            return None;
        }
        let mut digits = self.coefficient.clone();
        digits.extend(std::iter::repeat_n('0', self.exponent.max(0) as usize));
        // At least one digit before the point, then the point at its place.
        let padding = (scale + 1 - digits.len() as i64).max(0) as usize;
        digits.insert_str(0, &"0".repeat(padding));
        let (whole, fraction) = digits.split_at(digits.len() - scale as usize);
        let mut aligned = "0".repeat((4 - whole.len() % 4) % 4) + whole;
        let mut weight = (aligned.len() / 4) as i64 - 1;
        aligned.push_str(fraction);
        aligned.extend(std::iter::repeat_n('0', (4 - fraction.len() % 4) % 4));
        let mut groups: Vec<i16> = aligned
            .as_bytes()
            .chunks(4)
            .map(|chunk| {
                std::str::from_utf8(chunk)
                    .expect("digits")
                    .parse()
                    .expect("digits")
            })
            .collect();
        let leading = groups.iter().take_while(|&&group| group == 0).count();
        groups.drain(..leading);
        weight -= leading as i64;
        while groups.last() == Some(&0) {
            groups.pop();
        }
        if groups.is_empty() {
            weight = 0;
        }
        let sign: u16 = if self.negative && !groups.is_empty() {
            0x4000
        } else {
            0
        };
        output.extend_from_slice(&(groups.len() as i16).to_be_bytes());
        output.extend_from_slice(&(weight as i16).to_be_bytes());
        output.extend_from_slice(&sign.to_be_bytes());
        output.extend_from_slice(&(scale as u16).to_be_bytes());
        for group in groups {
            output.extend_from_slice(&group.to_be_bytes());
        }
        Some(())
    }

    /// The decimal of a binary `numeric`, or `None` for NaN and infinity.
    pub fn from_postgres(raw: &[u8]) -> Option<Decimal> {
        let word = |at: usize| Some(u16::from_be_bytes(raw.get(at..at + 2)?.try_into().ok()?));
        let (count, weight, sign, scale) = (word(0)?, word(2)? as i16, word(4)?, word(6)?);
        if !matches!(sign, 0 | 0x4000) {
            return None;
        }
        // The group worth 10000 to the power of `index`.
        let group = |index: i64| -> Option<u16> {
            let at = weight as i64 - index;
            if (0..count as i64).contains(&at) {
                word(8 + 2 * at as usize)
            } else {
                Some(0)
            }
        };
        // Every group from the larger of the weight and 0 down to the last one in the scale.
        let mut digits = String::new();
        let last = -((scale as i64 + 3) / 4);
        for index in (last..=(weight as i64).max(0)).rev() {
            write!(digits, "{:04}", group(index)?).expect("a string takes any text");
        }
        let fraction_groups = -last as usize;
        digits.truncate(digits.len() - fraction_groups * 4 + scale as usize);
        Some(Decimal::new(sign == 0x4000, &digits, -(scale as i64)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates_round_trip() {
        for days in [FIRST_DAY, LAST_DAY, 0, -1, 10_957, 19_797, 11_016] {
            let mut text = String::new();
            write_date(&mut text, days);
            assert_eq!(parse_date(&text), Some(days), "{text}");
        }
        assert_eq!(FIRST_DAY, -719_162);
        let refused = [
            "2026-02-29",
            "2026-13-01",
            "0000-01-01",
            "2026-1-01",
            "2026/01/01",
            "+026-01-01",
        ];
        for text in refused {
            assert_eq!(parse_date(text), None, "{text}");
        }
        assert!(parse_date("2024-02-29").is_some());
    }

    #[test]
    fn reads_and_writes_datetimes() {
        let cases = [
            ("2026-03-15T10:00:00Z", "2026-03-15T10:00:00Z"),
            ("2026-03-15 10:00Z", "2026-03-15T10:00:00Z"),
            ("2026-03-15T10:00:00.5+01:00", "2026-03-15T09:00:00.500000Z"),
            (
                "2026-03-15T00:30:00.000001-00:45",
                "2026-03-15T01:15:00.000001Z",
            ),
            ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
            ("9999-12-31T23:59:59.999999Z", "9999-12-31T23:59:59.999999Z"),
        ];
        for (text, expected) in cases {
            let mut output = String::new();
            write_datetime(&mut output, parse_datetime(text).expect(text));
            assert_eq!(output, expected);
        }
        let refused = [
            "2026-03-15T10:00:00",
            "2026-03-15T10:00:00.1234567Z",
            "2026-03-15T24:00:00Z",
            "2026-03-15T10:00.5Z",
            "2026-03-15T10:00:00.Z",
            "2026-03-15T10:00:00+1:00",
            "2026-03-15T10Z",
            "0001-01-01T00:00:00+01:00",
            "2026-03-15X10:00:00Z",
        ];
        for text in refused {
            assert_eq!(parse_datetime(text), None, "{text}");
        }
    }

    #[test]
    fn reads_and_writes_uuids() {
        let expected = "12345678-9abc-def0-1234-56789abcdef0";
        for text in [expected, "123456789ABCDEF0123456789ABCDEF0"] {
            let mut output = String::new();
            write_uuid(&mut output, &parse_uuid(text).expect(text));
            assert_eq!(output, expected);
        }
        for text in [
            "{12345678-9abc-def0-1234-56789abcdef0}",
            "12345678-9abc-def0-1234-56789abcdefg",
            "1234",
        ] {
            assert_eq!(parse_uuid(text), None, "{text}");
        }
    }

    #[test]
    fn writes_decimals_like_python() {
        let cases = [
            ("1.50", "1.50"),
            ("-0", "-0"),
            ("0.000", "0.000"),
            ("0.0000001", "1E-7"),
            ("0.00000010", "1.0E-7"),
            ("1e2", "1E+2"),
            ("100", "100"),
            ("0.000001", "0.000001"),
            (".5", "0.5"),
            ("5.", "5"),
            ("1.23E-10", "1.23E-10"),
            ("00012.3400", "12.3400"),
            ("0E-8", "0E-8"),
        ];
        for (text, expected) in cases {
            let mut output = String::new();
            Decimal::parse(text).expect(text).write(&mut output);
            assert_eq!(output, expected, "{text}");
        }
        for text in [
            "NaN", "inf", "1_0", " 1", "", ".", "e5", "1e", "1.2.3", "--1",
        ] {
            assert_eq!(Decimal::parse(text), None, "{text}");
        }
        let same = |a, b| {
            Decimal::parse(a)
                .unwrap()
                .same_value(&Decimal::parse(b).unwrap())
        };
        assert!(same("1.0", "1.00") && same("0", "-0.00") && same("1e2", "100"));
        assert!(!same("1", "-1") && !same("1", "10"));
    }

    #[test]
    fn decimals_round_trip_through_postgres() {
        let cases = [
            "0",
            "1",
            "-1",
            "1.50",
            "12345.6789",
            "0.0001",
            "0.00001",
            "-99999999.99999",
            "1E+5",
            "10000",
            "0.000",
            "123456789012345678901234567890.123456789",
        ];
        for text in cases {
            let decimal = Decimal::parse(text).unwrap();
            let mut raw = Vec::new();
            decimal.to_postgres(&mut raw).unwrap();
            let back = Decimal::from_postgres(&raw).unwrap();
            assert!(back.same_value(&decimal), "{text}: {back:?}");
            assert_eq!(back.exponent, decimal.exponent.min(0), "{text}");
        }
        assert_eq!(
            Decimal::parse("1e200000")
                .unwrap()
                .to_postgres(&mut Vec::new()),
            None
        );
        assert_eq!(Decimal::parse("1e1000001"), None);
    }
}
