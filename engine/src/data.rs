use std::cmp::Ordering;
use std::error::Error;

use bytes::BytesMut;
use serde::Deserialize;
use tokio_postgres::types::{FromSql, IsNull, ToSql, Type};

use crate::formats::{self, Decimal};
use crate::ir::Dataclass;
use crate::json;

type AnyError = Box<dyn Error + Sync + Send>;

/// A value in a handler, or a database column.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Data<'a> {
    Null,
    Bool(bool),
    Int(i64),
    /// Never NaN or infinite.
    Float(f64),
    /// Days since 1970-01-01, within Python's years 1 to 9999.
    Date(i64),
    /// Microseconds since 1970 in UTC, within Python's years 1 to 9999.
    DateTime(i64),
    Uuid([u8; 16]),
    /// Any text `Decimal::parse` takes, which keeps its digits as written.
    Decimal(&'a str),
    Text(&'a str),
    List(&'a [Data<'a>]),
    Object(&'a Dataclass, &'a [Data<'a>]),
}

impl<'a> Data<'a> {
    pub fn write_json(&self, output: &mut Vec<u8>) {
        match self {
            Data::Null => output.extend_from_slice(b"null"),
            Data::Bool(true) => output.extend_from_slice(b"true"),
            Data::Bool(false) => output.extend_from_slice(b"false"),
            Data::Int(number) => {
                output.extend_from_slice(itoa::Buffer::new().format(*number).as_bytes());
            }
            Data::Float(number) => json::write_float(output, *number),
            Data::Date(_) | Data::DateTime(_) | Data::Uuid(_) | Data::Decimal(_) => {
                let mut text = String::new();
                self.write_text(&mut text);
                json::write_string(output, &text);
            }
            Data::Text(text) => json::write_string(output, text),
            Data::List(items) => {
                output.push(b'[');
                for (index, item) in items.iter().enumerate() {
                    if index > 0 {
                        output.push(b',');
                    }
                    item.write_json(output);
                }
                output.push(b']');
            }
            Data::Object(dataclass, values) => {
                output.push(b'{');
                for (index, ((name, _), value)) in dataclass.fields.iter().zip(*values).enumerate()
                {
                    if index > 0 {
                        output.push(b',');
                    }
                    json::write_string(output, name);
                    output.push(b':');
                    value.write_json(output);
                }
                output.push(b'}');
            }
        }
    }

    /// As `str()` in Python, for the kinds JSON has no type for.
    fn write_text(&self, output: &mut String) {
        match self {
            Data::Date(days) => formats::write_date(output, *days),
            Data::DateTime(micros) => formats::write_datetime(output, *micros),
            Data::Uuid(bytes) => formats::write_uuid(output, bytes),
            Data::Decimal(text) => decimal(text).write(output),
            _ => unreachable!("JSON has a type for {self:?}"),
        }
    }

    /// As in Python.
    pub fn is_true(&self) -> bool {
        match self {
            Data::Decimal(text) => !decimal(text).is_zero(),
            Data::Float(value) => *value != 0.0,
            _ => !matches!(
                self,
                Data::Null | Data::Bool(false) | Data::Int(0) | Data::Text("") | Data::List([])
            ),
        }
    }

    /// As `==` in Python, where `1 == 1.0`.
    pub fn equals(self, other: Self) -> bool {
        match (self, other) {
            (Data::Int(_) | Data::Float(_), Data::Int(_) | Data::Float(_)) => {
                self.compare(other) == Some(Ordering::Equal)
            }
            (Data::List(left), Data::List(right)) => {
                left.len() == right.len() && left.iter().zip(right).all(|(a, b)| a.equals(*b))
            }
            (Data::Object(left, a), Data::Object(right, b)) => {
                left == right && a.iter().zip(b).all(|(a, b)| a.equals(*b))
            }
            (Data::Decimal(left), Data::Decimal(right)) => {
                decimal(left).same_value(&decimal(right))
            }
            _ => self == other,
        }
    }

    // `None` below is an overflow, a division by zero or a wrong type.

    pub fn compare(self, other: Self) -> Option<Ordering> {
        match (self, other) {
            (Data::Int(left), Data::Int(right)) => Some(left.cmp(&right)),
            (Data::Float(left), Data::Float(right)) => left.partial_cmp(&right),
            (Data::Int(left), Data::Float(right)) => Some(compare_exactly(left, right)),
            (Data::Float(left), Data::Int(right)) => Some(compare_exactly(right, left).reverse()),
            (Data::Text(left), Data::Text(right)) => Some(left.cmp(right)),
            (Data::Date(left), Data::Date(right)) => Some(left.cmp(&right)),
            (Data::DateTime(left), Data::DateTime(right)) => Some(left.cmp(&right)),
            _ => None,
        }
    }

    /// With an int and a float, the int becomes a float, as in Python.
    pub fn calculate(
        self,
        other: Self,
        ints: fn(i64, i64) -> Option<i64>,
        floats: fn(f64, f64) -> Option<f64>,
    ) -> Option<Self> {
        let float = |data| match data {
            Data::Int(value) => Some(value as f64),
            Data::Float(value) => Some(value),
            _ => None,
        };
        match (self, other) {
            (Data::Int(left), Data::Int(right)) => ints(left, right).map(Data::Int),
            _ => floats(float(self)?, float(other)?)
                .filter(|result| result.is_finite())
                .map(Data::Float),
        }
    }

    pub fn len(self) -> Option<Self> {
        let len = match self {
            Data::Text(text) => text.chars().count(),
            Data::List(items) => items.len(),
            _ => return None,
        };
        Some(Data::Int(len as i64))
    }

    pub fn field(self, index: Self) -> Option<Self> {
        match (self, index) {
            (Data::Object(_, values), Data::Int(index)) => values.get(index as usize).copied(),
            _ => None,
        }
    }

    pub fn converts_to(&self, expected: &Type) -> bool {
        self.to_sql(expected, &mut BytesMut::new()).is_ok()
    }
}

/// Compares exactly, even where the int has no exact float.
fn compare_exactly(int: i64, float: f64) -> Ordering {
    // 2^63, the first float above every i64.
    const LIMIT: f64 = 9_223_372_036_854_775_808.0;
    if float >= LIMIT {
        return Ordering::Less;
    }
    if float < -LIMIT {
        return Ordering::Greater;
    }
    let whole = float.trunc();
    match int.cmp(&(whole as i64)) {
        Ordering::Equal => 0.0.partial_cmp(&(float - whole)).expect("finite"),
        unequal => unequal,
    }
}

/// `left // right` and `left % right` for floats, as CPython's `float_divmod` does it.
pub fn float_divmod(left: f64, right: f64) -> Option<(f64, f64)> {
    if right == 0.0 {
        return None;
    }
    let mut remainder = left % right;
    let mut quotient = (left - remainder) / right;
    if remainder != 0.0 {
        if (right < 0.0) != (remainder < 0.0) {
            remainder += right;
            quotient -= 1.0;
        }
    } else {
        remainder = 0.0_f64.copysign(right);
    }
    let floored = if quotient != 0.0 {
        let floored = quotient.floor();
        if quotient - floored > 0.5 {
            floored + 1.0
        } else {
            floored
        }
    } else {
        0.0_f64.copysign(left / right)
    };
    Some((floored, remainder))
}

/// Rounds down, as in Python.
pub fn floor_divide(left: i64, right: i64) -> Option<i64> {
    let quotient = left.checked_div(right)?;
    let is_rounded_up = left % right != 0 && (left < 0) != (right < 0);
    Some(quotient - i64::from(is_rounded_up))
}

/// Has the sign of `right`, as in Python.
pub fn floor_remainder(left: i64, right: i64) -> Option<i64> {
    if right == 0 {
        return None;
    }
    // Only `i64::MIN % -1` wraps, to the correct 0.
    let remainder = left.wrapping_rem(right);
    let has_wrong_sign = remainder != 0 && (remainder < 0) != (right < 0);
    Some(remainder + if has_wrong_sign { right } else { 0 })
}

/// A scalar from the IR.
#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(untagged)]
pub enum Literal {
    Null,
    Bool(bool),
    Int(i64),
    Float(#[serde(deserialize_with = "float")] f64),
    Text(String),
}

/// Only a number written as a float, so that a too large int stays an error.
fn float<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<f64, D::Error> {
    let number = serde_json::Number::deserialize(deserializer)?;
    number
        .as_f64()
        .filter(|_| number.is_f64())
        .ok_or_else(|| serde::de::Error::custom("not a float"))
}

impl Literal {
    pub fn scalar(&self) -> Data<'_> {
        match self {
            Literal::Null => Data::Null,
            Literal::Bool(value) => Data::Bool(*value),
            Literal::Int(value) => Data::Int(*value),
            Literal::Float(value) => Data::Float(*value),
            Literal::Text(value) => Data::Text(value),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Str,
    Int,
    Bool,
    Float,
    Decimal,
    Date,
    Datetime,
    Uuid,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Str => "str",
            Kind::Int => "int",
            Kind::Bool => "bool",
            Kind::Float => "float",
            Kind::Decimal => "decimal",
            Kind::Date => "date",
            Kind::Datetime => "datetime with a time zone",
            Kind::Uuid => "uuid",
        }
    }

    pub fn accepts(self, scalar: Data) -> bool {
        matches!(
            (self, scalar),
            (Kind::Str, Data::Text(_))
                | (Kind::Int, Data::Int(_))
                | (Kind::Bool, Data::Bool(_))
                | (Kind::Float, Data::Float(_))
                | (Kind::Decimal, Data::Decimal(_))
                | (Kind::Date, Data::Date(_))
                | (Kind::Datetime, Data::DateTime(_))
                | (Kind::Uuid, Data::Uuid(_))
        )
    }

    /// The value of this kind for a value from JSON, or `None` if there is none.
    pub fn read(self, value: Data<'_>) -> Option<Data<'_>> {
        match (self, value) {
            (Kind::Float, Data::Int(value)) => Some(Data::Float(value as f64)),
            (Kind::Decimal | Kind::Date | Kind::Datetime | Kind::Uuid, Data::Text(text)) => {
                self.parse(text)
            }
            _ if self.accepts(value) => Some(value),
            _ => None,
        }
    }

    /// The value of this kind for text in a path or query.
    pub fn parse(self, text: &str) -> Option<Data<'_>> {
        match (self, text) {
            (Kind::Bool, "true") => Some(Data::Bool(true)),
            (Kind::Bool, "false") => Some(Data::Bool(false)),
            (Kind::Bool, _) => None,
            (Kind::Int, _) if !text.starts_with('+') && text.len() <= MAX_NUMBER_TEXT => {
                text.parse().ok().map(Data::Int)
            }
            (Kind::Int, _) => None,
            (Kind::Float, _) => parse_float(text).map(Data::Float),
            (Kind::Decimal, _) => Decimal::parse(text).map(|_| Data::Decimal(text)),
            (Kind::Date, _) => formats::parse_date(text).map(Data::Date),
            (Kind::Datetime, _) => formats::parse_datetime(text).map(Data::DateTime),
            (Kind::Uuid, _) => formats::parse_uuid(text).map(Data::Uuid),
            (Kind::Str, _) => Some(Data::Text(text)),
        }
    }

    /// Whether a column of this type can be read as this kind.
    pub fn reads(self, column: &Type) -> bool {
        match self {
            Kind::Str => [Type::TEXT, Type::VARCHAR].contains(column),
            _ => self.fits(column),
        }
    }

    /// The type to declare when Postgres cannot infer one.
    pub fn postgres(self) -> Type {
        match self {
            Kind::Str => Type::TEXT,
            Kind::Int => Type::INT8,
            Kind::Bool => Type::BOOL,
            Kind::Float => Type::FLOAT8,
            Kind::Decimal => Type::NUMERIC,
            Kind::Date => Type::DATE,
            Kind::Datetime => Type::TIMESTAMPTZ,
            Kind::Uuid => Type::UUID,
        }
    }

    /// Whether Postgres can take this kind where it expects `expected`.
    pub fn fits(self, expected: &Type) -> bool {
        match self {
            Kind::Str => true,
            Kind::Int => [Type::INT2, Type::INT4, Type::INT8].contains(expected),
            Kind::Bool => *expected == Type::BOOL,
            Kind::Float => [Type::FLOAT4, Type::FLOAT8].contains(expected),
            _ => *expected == self.postgres(),
        }
    }
}

/// A `Data::Decimal`, which was checked when it was made.
fn decimal(text: &str) -> Decimal {
    Decimal::parse(text).expect("a checked decimal")
}

/// A Postgres `numeric`, which `Data` cannot borrow because its text has to be made.
pub struct Numeric(pub String);

impl<'a> FromSql<'a> for Numeric {
    fn from_sql(_: &Type, raw: &'a [u8]) -> Result<Self, AnyError> {
        let decimal = Decimal::from_postgres(raw).ok_or("NaN or infinity cannot be a Decimal")?;
        let mut text = String::new();
        decimal.write(&mut text);
        Ok(Numeric(text))
    }

    fn accepts(kind: &Type) -> bool {
        *kind == Type::NUMERIC
    }
}

/// Postgres counts days and microseconds from 2000-01-01.
const POSTGRES_DAYS: i64 = 10_957;
const POSTGRES_MICROS: i64 = POSTGRES_DAYS * formats::MICROS_PER_DAY;

/// The longest number in a path or query.
const MAX_NUMBER_TEXT: usize = 4000;

/// Python's `float()` without NaN, infinity, spaces or underscores.
fn parse_float(text: &str) -> Option<f64> {
    let is_plain = text.len() <= MAX_NUMBER_TEXT
        && text.bytes().any(|byte| byte.is_ascii_digit())
        && text
            .bytes()
            .all(|byte| byte.is_ascii_digit() || matches!(byte, b'+' | b'-' | b'.' | b'e' | b'E'));
    let value: f64 = text.parse().ok().filter(|_| is_plain)?;
    value.is_finite().then_some(value)
}

pub fn is_supported(kind: &Type) -> bool {
    [
        Type::BOOL,
        Type::INT2,
        Type::INT4,
        Type::INT8,
        Type::FLOAT4,
        Type::FLOAT8,
        Type::NUMERIC,
        Type::DATE,
        Type::TIMESTAMPTZ,
        Type::UUID,
        Type::TEXT,
        Type::VARCHAR,
    ]
    .contains(kind)
}

impl<'a> FromSql<'a> for Data<'a> {
    fn from_sql(kind: &Type, raw: &'a [u8]) -> Result<Self, AnyError> {
        Ok(match *kind {
            Type::BOOL => Data::Bool(bool::from_sql(kind, raw)?),
            Type::INT2 => Data::Int(i16::from_sql(kind, raw)?.into()),
            Type::INT4 => Data::Int(i32::from_sql(kind, raw)?.into()),
            Type::INT8 => Data::Int(i64::from_sql(kind, raw)?),
            Type::FLOAT4 => finite(f32::from_sql(kind, raw)?.into())?,
            Type::FLOAT8 => finite(f64::from_sql(kind, raw)?)?,
            Type::DATE => {
                let days = i64::from(i32::from_sql(kind, raw)?) + POSTGRES_DAYS;
                in_python(days, 1)?;
                Data::Date(days)
            }
            Type::TIMESTAMPTZ => {
                let micros = i64::from_sql(kind, raw)?.saturating_add(POSTGRES_MICROS);
                in_python(micros, formats::MICROS_PER_DAY)?;
                Data::DateTime(micros)
            }
            Type::UUID => Data::Uuid(raw.try_into()?),
            _ => Data::Text(<&str>::from_sql(kind, raw)?),
        })
    }

    fn from_sql_null(_: &Type) -> Result<Self, AnyError> {
        Ok(Data::Null)
    }

    fn accepts(kind: &Type) -> bool {
        is_supported(kind)
    }
}

/// Text is converted to whatever type Postgres expects.
impl ToSql for Data<'_> {
    fn to_sql(&self, kind: &Type, output: &mut BytesMut) -> Result<IsNull, AnyError> {
        match (*self, kind.clone()) {
            (Data::Null, _) => Ok(IsNull::Yes),
            (Data::Bool(value), Type::BOOL) => value.to_sql(kind, output),
            (Data::Int(value), Type::INT2) => i16::try_from(value)?.to_sql(kind, output),
            (Data::Int(value), Type::INT4) => i32::try_from(value)?.to_sql(kind, output),
            (Data::Int(value), Type::INT8) => value.to_sql(kind, output),
            (Data::Float(value), Type::FLOAT4) => {
                let single = value as f32;
                if single.is_infinite() {
                    return Err("out of float4 range".into());
                }
                single.to_sql(kind, output)
            }
            (Data::Float(value), Type::FLOAT8) => value.to_sql(kind, output),
            (Data::Date(days), Type::DATE) => {
                i32::try_from(days - POSTGRES_DAYS)?.to_sql(kind, output)
            }
            (Data::DateTime(micros), Type::TIMESTAMPTZ) => {
                (micros - POSTGRES_MICROS).to_sql(kind, output)
            }
            (Data::Uuid(bytes), Type::UUID) => {
                output.extend_from_slice(&bytes);
                Ok(IsNull::No)
            }
            (Data::Decimal(text), Type::NUMERIC) => {
                let mut raw = Vec::new();
                decimal(text)
                    .to_postgres(&mut raw)
                    .ok_or("too large for numeric")?;
                output.extend_from_slice(&raw);
                Ok(IsNull::No)
            }
            (Data::Text(text), Type::FLOAT4 | Type::FLOAT8) => {
                let value = parse_float(text).ok_or("not a number")?;
                Data::Float(value).to_sql(kind, output)
            }
            (Data::Text(text), Type::NUMERIC | Type::DATE | Type::TIMESTAMPTZ | Type::UUID) => {
                let kind_of = [Kind::Decimal, Kind::Date, Kind::Datetime, Kind::Uuid];
                let parsed = kind_of.iter().find(|of| of.postgres() == *kind);
                let value = parsed.and_then(|of| of.parse(text)).ok_or("not valid")?;
                value.to_sql(kind, output)
            }
            (Data::Text(text), Type::BOOL) => parse_bool(text)?.to_sql(kind, output),
            (Data::Text(text), Type::INT2) => text.parse::<i16>()?.to_sql(kind, output),
            (Data::Text(text), Type::INT4) => text.parse::<i32>()?.to_sql(kind, output),
            (Data::Text(text), Type::INT8) => text.parse::<i64>()?.to_sql(kind, output),
            (Data::Text(text), _) if !text.contains('\0') => text.to_sql(kind, output),
            _ => Err(format!("not a valid {kind}").into()),
        }
    }

    fn accepts(kind: &Type) -> bool {
        is_supported(kind)
    }

    tokio_postgres::types::to_sql_checked!();
}

/// Postgres has dates Python cannot have, like infinity or 4713 BC.
fn in_python(value: i64, per_day: i64) -> Result<(), AnyError> {
    let range = formats::FIRST_DAY * per_day..(formats::LAST_DAY + 1) * per_day;
    if range.contains(&value) {
        Ok(())
    } else {
        Err("a date outside the years 1 to 9999".into())
    }
}

/// Python has no NaN or infinity in JSON, so neither comes from Postgres.
fn finite<'a>(value: f64) -> Result<Data<'a>, AnyError> {
    if value.is_finite() {
        Ok(Data::Float(value))
    } else {
        Err(format!("{value} cannot be written as JSON").into())
    }
}

fn parse_bool(text: &str) -> Result<bool, AnyError> {
    match text.to_ascii_lowercase().as_str() {
        "true" | "t" | "yes" | "y" | "on" | "1" => Ok(true),
        "false" | "f" | "no" | "n" | "off" | "0" => Ok(false),
        _ => Err("not a boolean".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_arguments_like_the_expected_type() {
        let cases = [
            ("32767", Type::INT2, true),
            ("32768", Type::INT2, false),
            ("-2147483648", Type::INT4, true),
            ("2147483648", Type::INT4, false),
            ("9223372036854775807", Type::INT8, true),
            ("9223372036854775808", Type::INT8, false),
            ("1 OR 1=1", Type::INT4, false),
            ("1.0", Type::INT4, false),
            ("\u{661}", Type::INT4, false),
            ("", Type::INT4, false),
            ("TRUE", Type::BOOL, true),
            ("off", Type::BOOL, true),
            ("maybe", Type::BOOL, false),
            ("'; DROP TABLE users; --", Type::TEXT, true),
            ("a\0b", Type::TEXT, false),
            ("a\0b", Type::VARCHAR, false),
        ];
        for (text, kind, expected) in cases {
            assert_eq!(
                Data::Text(text).converts_to(&kind),
                expected,
                "{text:?} as {kind}"
            );
        }
    }

    #[test]
    fn divides_like_python() {
        let cases = [
            (7, 2, Some(3), Some(1)),
            (-7, 2, Some(-4), Some(1)),
            (7, -2, Some(-4), Some(-1)),
            (-7, -2, Some(3), Some(-1)),
            (-6, 2, Some(-3), Some(0)),
            (1, i64::MIN, Some(-1), Some(i64::MIN + 1)),
            (i64::MIN, i64::MAX, Some(-2), Some(i64::MAX - 1)),
            (i64::MIN, -1, None, Some(0)),
            (1, 0, None, None),
        ];
        for (left, right, quotient, remainder) in cases {
            assert_eq!(floor_divide(left, right), quotient, "{left} // {right}");
            assert_eq!(floor_remainder(left, right), remainder, "{left} % {right}");
        }
    }

    #[test]
    fn converts_typed_inputs() {
        let cases = [
            (Data::Int(32767), Type::INT2, true),
            (Data::Int(32768), Type::INT2, false),
            (Data::Int(1 << 31), Type::INT4, false),
            (Data::Int(i64::MIN), Type::INT8, true),
            (Data::Null, Type::INT4, true),
            (Data::Null, Type::TEXT, true),
            (Data::Bool(true), Type::BOOL, true),
            (Data::Bool(true), Type::TEXT, false),
            (Data::Int(1), Type::TEXT, false),
        ];
        for (scalar, kind, expected) in cases {
            assert_eq!(scalar.converts_to(&kind), expected, "{scalar:?} as {kind}");
        }
    }

    #[test]
    fn writes_floats_like_python() {
        let cases = [
            (1.0_f64, "1.0"),
            (0.1_f64, "0.1"),
            (-0.0_f64, "-0.0"),
            (1e+16_f64, "1e+16"),
            (1e-05_f64, "1e-05"),
            (0.0001_f64, "0.0001"),
            (123456789012345.6_f64, "123456789012345.6"),
            (1234567890123456.8_f64, "1234567890123456.8"),
            (1.5e+300_f64, "1.5e+300"),
            (5e-324_f64, "5e-324"),
            (2.5_f64, "2.5"),
            (-1e+22_f64, "-1e+22"),
            (0.30000000000000004_f64, "0.30000000000000004"),
            (1000000000000000.0_f64, "1000000000000000.0"),
            (9999999999999998.0_f64, "9999999999999998.0"),
            (9.223372036854776e+18_f64, "9.223372036854776e+18"),
        ];
        for (value, expected) in cases {
            let mut output = Vec::new();
            json::write_float(&mut output, value);
            assert_eq!(String::from_utf8(output).unwrap(), expected, "{value:e}");
        }
    }

    #[test]
    fn divides_floats_like_python() {
        let cases = [
            (7.0_f64, 2.0_f64, 3.0_f64, 1.0_f64),
            (-7.0_f64, 2.0_f64, -4.0_f64, 1.0_f64),
            (7.0_f64, -2.0_f64, -4.0_f64, -1.0_f64),
            (-7.0_f64, -2.0_f64, 3.0_f64, -1.0_f64),
            (0.0_f64, -3.0_f64, -0.0_f64, -0.0_f64),
            (-0.0_f64, 3.0_f64, -0.0_f64, 0.0_f64),
            (5.5_f64, 0.5_f64, 11.0_f64, 0.0_f64),
            (-1.0_f64, 1e+300_f64, -1.0_f64, 1e+300_f64),
            (0.1_f64, 0.03_f64, 3.0_f64, 0.010000000000000009_f64),
        ];
        for (left, right, quotient, remainder) in cases {
            let (q, r) = float_divmod(left, right).unwrap();
            assert_eq!(
                (q.to_bits(), r.to_bits()),
                (quotient.to_bits(), remainder.to_bits()),
                "{left} {right}"
            );
        }
        assert_eq!(float_divmod(1.0, 0.0), None);
    }

    #[test]
    fn compares_ints_and_floats_exactly() {
        let cases = [
            (
                9007199254740993_i64,
                9007199254740992.0_f64,
                Ordering::Greater,
            ),
            (
                -9223372036854775808_i64,
                -9.223372036854776e+18_f64,
                Ordering::Equal,
            ),
            (
                9223372036854775807_i64,
                9.223372036854776e+18_f64,
                Ordering::Less,
            ),
            (3_i64, 3.5_f64, Ordering::Less),
            (-3_i64, -3.5_f64, Ordering::Greater),
            (0_i64, -0.0_f64, Ordering::Equal),
            (5_i64, 1e+300_f64, Ordering::Less),
            (5_i64, -1e+300_f64, Ordering::Greater),
        ];
        for (int, float, expected) in cases {
            assert_eq!(
                Data::Int(int).compare(Data::Float(float)),
                Some(expected),
                "{int} {float}"
            );
            assert_eq!(
                Data::Float(float).compare(Data::Int(int)),
                Some(expected.reverse())
            );
        }
        assert!(Data::Int(1).equals(Data::Float(1.0)));
    }

    #[test]
    fn parses_floats_like_python_without_nan() {
        for (text, expected) in [
            ("1.5", Some(1.5)),
            ("-2", Some(-2.0)),
            ("1e3", Some(1000.0)),
            (".5", Some(0.5)),
            ("nan", None),
            ("inf", None),
            ("1e999", None),
            ("1_0", None),
            (" 1", None),
            ("", None),
            ("e", None),
        ] {
            assert_eq!(Kind::Float.parse(text), expected.map(Data::Float), "{text}");
        }
    }
}
