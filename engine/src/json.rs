use crate::inputs::Found;

/// Only escapes what JSON requires, like `json.dumps(text, ensure_ascii=False)`.
pub fn write_string(output: &mut Vec<u8>, text: &str) {
    output.push(b'"');
    let mut copied = 0;
    for (index, byte) in text.bytes().enumerate() {
        if !matches!(byte, b'"' | b'\\' | ..b' ') {
            continue;
        }
        output.extend_from_slice(&text.as_bytes()[copied..index]);
        copied = index + 1;
        match byte {
            b'"' => output.extend_from_slice(b"\\\""),
            b'\\' => output.extend_from_slice(b"\\\\"),
            b'\n' => output.extend_from_slice(b"\\n"),
            b'\r' => output.extend_from_slice(b"\\r"),
            b'\t' => output.extend_from_slice(b"\\t"),
            0x08 => output.extend_from_slice(b"\\b"),
            0x0c => output.extend_from_slice(b"\\f"),
            _ => {
                let digit = |value: u8| b"0123456789abcdef"[value as usize];
                output.extend_from_slice(b"\\u00");
                output.extend_from_slice(&[digit(byte >> 4), digit(byte & 15)]);
            }
        }
    }
    output.extend_from_slice(&text.as_bytes()[copied..]);
    output.push(b'"');
}

/// Writes a finite float as Python's `repr`: the shortest digits that read back the
/// same, in plain notation from 1e-4 to below 1e16, like `1.0`, `1e+16` and `1e-05`.
pub fn write_float(output: &mut Vec<u8>, value: f64) {
    if value == 0.0 {
        let zero: &[u8] = if value.is_sign_negative() {
            b"-0.0"
        } else {
            b"0.0"
        };
        return output.extend_from_slice(zero);
    }
    // Ryu picks the same digits as Python: Rust's `{:e}` rounds a tie up, not to even.
    let mut buffer = ryu::Buffer::new();
    let text = buffer.format_finite(value);
    let (sign, text) = match text.strip_prefix('-') {
        Some(rest) => ("-", rest),
        None => ("", text),
    };
    let (mantissa, exponent) = text.split_once('e').unwrap_or((text, "0"));
    let (whole, fraction) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    let all = format!("{whole}{fraction}");
    let significant = all.trim_start_matches('0');
    let digits = significant.trim_end_matches('0');
    // The power of ten of the first digit.
    let exponent = exponent
        .parse::<i32>()
        .expect("ryu writes an integer exponent")
        + whole.len() as i32
        - 1
        - (all.len() - significant.len()) as i32;
    output.extend_from_slice(sign.as_bytes());
    let text = if (-4..16).contains(&exponent) {
        let point = exponent + 1;
        if point <= 0 {
            format!("0.{}{digits}", "0".repeat(-point as usize))
        } else if point as usize >= digits.len() {
            format!("{digits}{}.0", "0".repeat(point as usize - digits.len()))
        } else {
            let (whole, fraction) = digits.split_at(point as usize);
            format!("{whole}.{fraction}")
        }
    } else {
        let (first, rest) = digits.split_at(1);
        let point = if rest.is_empty() { "" } else { "." };
        let exponent_sign = if exponent < 0 { '-' } else { '+' };
        format!("{first}{point}{rest}e{exponent_sign}{:02}", exponent.abs())
    };
    output.extend_from_slice(text.as_bytes());
}

/// Python refuses to read longer integers.
const MAX_INT_DIGITS: usize = 4300;

/// Accepts what `json.loads` accepts, except `NaN` and `Infinity`. It never recurses, so
/// nesting cannot overflow the stack. `None` means the JSON is invalid.
pub struct Parser<'a> {
    text: &'a str,
    position: usize,
}

impl<'a> Parser<'a> {
    pub fn new(body: &'a [u8]) -> Option<Self> {
        let text = std::str::from_utf8(body).ok()?;
        let mut parser = Parser { text, position: 0 };
        parser.skip_whitespace();
        Some(parser)
    }

    pub fn starts_object(&self) -> bool {
        self.peek() == Some(b'{')
    }

    pub fn starts_list(&self) -> bool {
        self.peek() == Some(b'[')
    }

    pub fn starts_null(&self) -> bool {
        self.peek() == Some(b'n')
    }

    /// Enters a list. Returns whether there is an item to read.
    pub fn first_item(&mut self) -> Option<bool> {
        self.expect(b'[')?;
        self.skip_whitespace();
        Some(!self.take(b']'))
    }

    /// Continues after an item. Returns whether there is another one.
    pub fn next_item(&mut self) -> Option<bool> {
        self.skip_whitespace();
        if self.take(b']') {
            return Some(false);
        }
        self.expect(b',')?;
        self.skip_whitespace();
        Some(true)
    }

    /// Enters an object. Returns whether there is a key to read.
    pub fn first_key(&mut self) -> Option<bool> {
        self.expect(b'{')?;
        self.skip_whitespace();
        Some(!self.take(b'}'))
    }

    /// Continues after a value. Returns whether there is another key to read.
    pub fn next_key(&mut self) -> Option<bool> {
        self.skip_whitespace();
        if self.take(b'}') {
            return Some(false);
        }
        self.expect(b',')?;
        self.skip_whitespace();
        Some(true)
    }

    /// Appends the key to `text`. Returns whether it is valid Unicode.
    pub fn key(&mut self, text: &mut String) -> Option<bool> {
        self.expect(b'"')?;
        let is_unicode = self.string(text)?;
        self.skip_whitespace();
        self.expect(b':')?;
        self.skip_whitespace();
        Some(is_unicode)
    }

    /// Reads any value, appending it to `text` if it is a string.
    pub fn value(&mut self, text: &mut String) -> Option<Found> {
        match self.peek()? {
            b'{' | b'[' => {
                let start = text.len();
                self.skip_containers(text)?;
                text.truncate(start);
                Some(Found::Other)
            }
            _ => self.scalar(text),
        }
    }

    pub fn end(&mut self) -> Option<()> {
        self.skip_whitespace();
        (self.position == self.text.len()).then_some(())
    }

    fn scalar(&mut self, text: &mut String) -> Option<Found> {
        match self.peek()? {
            b'"' => {
                self.position += 1;
                let start = text.len();
                let is_unicode = self.string(text)?;
                Some(if is_unicode {
                    Found::Text(start..text.len())
                } else {
                    Found::Other
                })
            }
            b't' => self.word("true", Found::Bool(true)),
            b'f' => self.word("false", Found::Bool(false)),
            b'n' => self.word("null", Found::Null),
            _ => self.number(),
        }
    }

    fn skip_containers(&mut self, text: &mut String) -> Option<()> {
        let start = text.len();
        // The closing bracket of each open container.
        let mut open = Vec::new();
        loop {
            text.truncate(start);
            if self.take(b'{') {
                self.skip_whitespace();
                if !self.take(b'}') {
                    self.key(text)?;
                    open.push(b'}');
                    continue;
                }
            } else if self.take(b'[') {
                self.skip_whitespace();
                if !self.take(b']') {
                    open.push(b']');
                    continue;
                }
            } else {
                self.scalar(text)?;
            }

            // A value has ended, which may end the containers around it.
            loop {
                let Some(&close) = open.last() else {
                    return Some(());
                };
                self.skip_whitespace();
                if self.take(close) {
                    open.pop();
                    continue;
                }
                self.expect(b',')?;
                self.skip_whitespace();
                if close == b'}' {
                    self.key(text)?;
                }
                break;
            }
        }
    }

    /// Reads the rest of a string. Returns whether it is valid Unicode.
    fn string(&mut self, output: &mut String) -> Option<bool> {
        let mut is_unicode = true;
        loop {
            let rest = &self.text[self.position..];
            let length = rest
                .bytes()
                .position(|byte| matches!(byte, b'"' | b'\\' | ..b' '))?;
            output.push_str(&rest[..length]);
            self.position += length + 1;
            match rest.as_bytes()[length] {
                b'"' => return Some(is_unicode),
                b'\\' => match self.escape()? {
                    Some(character) => output.push(character),
                    None => is_unicode = false,
                },
                _ => return None,
            }
        }
    }

    /// Reads what follows a backslash. `Some(None)` is a lone surrogate.
    fn escape(&mut self) -> Option<Option<char>> {
        let byte = self.peek()?;
        self.position += 1;
        Some(Some(match byte {
            b'"' => '"',
            b'\\' => '\\',
            b'/' => '/',
            b'b' => '\x08',
            b'f' => '\x0c',
            b'n' => '\n',
            b'r' => '\r',
            b't' => '\t',
            b'u' => {
                let first = self.hex4()?;
                if !(0xD800..0xDC00).contains(&first) {
                    return Some(char::from_u32(first));
                }
                let after_first = self.position;
                if self.text[self.position..].starts_with("\\u") {
                    self.position += 2;
                    let second = self.hex4()?;
                    if (0xDC00..0xE000).contains(&second) {
                        let code = 0x10000 + ((first - 0xD800) << 10) + (second - 0xDC00);
                        return Some(char::from_u32(code));
                    }
                    self.position = after_first;
                }
                return Some(None);
            }
            _ => return None,
        }))
    }

    fn hex4(&mut self) -> Option<u32> {
        let digits = self.text.get(self.position..self.position + 4)?;
        self.position += 4;
        digits
            .chars()
            .try_fold(0, |code, digit| Some(code * 16 + digit.to_digit(16)?))
    }

    fn number(&mut self) -> Option<Found> {
        let start = self.position;
        self.take(b'-');
        let first = self.peek()?;
        let digits = self.skip_digits();
        if digits == 0 || (first == b'0' && digits > 1) {
            return None;
        }
        let integer = &self.text[start..self.position];

        let mut is_integer = true;
        if self.take(b'.') {
            is_integer = false;
            if self.skip_digits() == 0 {
                return None;
            }
        }
        if self.take(b'e') || self.take(b'E') {
            is_integer = false;
            let _ = self.take(b'+') || self.take(b'-');
            if self.skip_digits() == 0 {
                return None;
            }
        }
        if !is_integer {
            let number: f64 = self.text[start..self.position].parse().ok()?;
            // Python reads 1e999 as infinity, which no handler can use.
            return Some(if number.is_finite() {
                Found::Float(number)
            } else {
                Found::Other
            });
        }
        if digits > MAX_INT_DIGITS {
            return None;
        }
        Some(integer.parse().map_or(Found::Other, Found::Int))
    }

    fn skip_digits(&mut self) -> usize {
        let start = self.position;
        while matches!(self.peek(), Some(b'0'..=b'9')) {
            self.position += 1;
        }
        self.position - start
    }

    fn word(&mut self, word: &str, found: Found) -> Option<Found> {
        self.text[self.position..].starts_with(word).then(|| {
            self.position += word.len();
            found
        })
    }

    fn peek(&self) -> Option<u8> {
        self.text.as_bytes().get(self.position).copied()
    }

    fn take(&mut self, byte: u8) -> bool {
        let found = self.peek() == Some(byte);
        self.position += found as usize;
        found
    }

    fn expect(&mut self, byte: u8) -> Option<()> {
        self.take(byte).then_some(())
    }

    fn skip_whitespace(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t' | b'\n' | b'\r')) {
            self.position += 1;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn escapes_only_what_json_requires() {
        let cases = [
            ("", r#""""#),
            ("plain ~", r#""plain ~""#),
            ("a\"b\\c/", r#""a\"b\\c/""#),
            ("\n\r\t\u{8}\u{c}", r#""\n\r\t\b\f""#),
            ("\0\u{1f}\u{7f}", "\"\\u0000\\u001f\u{7f}\""),
            ("caf\u{e9}!", "\"caf\u{e9}!\""),
            ("\u{2028}\u{1f600}", "\"\u{2028}\u{1f600}\""),
        ];
        for (text, expected) in cases {
            let mut output = Vec::new();
            write_string(&mut output, text);
            assert_eq!(String::from_utf8(output).unwrap(), expected);
        }
    }

    fn parse(body: &str) -> Option<(Found, String)> {
        let mut text = String::new();
        let mut parser = Parser::new(body.as_bytes())?;
        let found = parser.value(&mut text)?;
        parser.end()?;
        Some((found, text))
    }

    #[test]
    fn parses_scalars() {
        let cases = [
            ("null", Found::Null),
            (" true\n", Found::Bool(true)),
            ("-0", Found::Int(0)),
            ("-9223372036854775808", Found::Int(i64::MIN)),
            ("9223372036854775808", Found::Other),
            ("1.0", Found::Float(1.0)),
            ("1e999", Found::Other),
            ("[]", Found::Other),
        ];
        for (body, expected) in cases {
            assert_eq!(parse(body).unwrap().0, expected, "{body}");
        }
        let (found, text) = parse(r#""a\"\n\/\u0041\ud83d\ude00""#).unwrap();
        assert_eq!(
            (found, text.as_str()),
            (Found::Text(0..9), "a\"\n/A\u{1f600}")
        );
        assert_eq!(parse(r#""\ud83d\u0041""#).unwrap().0, Found::Other);
    }

    #[test]
    fn rejects_invalid_json() {
        let cases = [
            "",
            " ",
            "{",
            "[1,]",
            r#"{"a":1,}"#,
            "{1:2}",
            "[1 2]",
            "01",
            "-",
            "1.",
            "1e",
            "+1",
            "NaN",
            "-Infinity",
            "tru",
            "truex",
            "{} {}",
            "\"",
            "\"\t\"",
            r#""\x""#,
            r#""\u00g0""#,
            r#""\u+123""#,
            "\u{feff}{}",
            "[}",
            "{]",
        ];
        for body in cases {
            assert_eq!(parse(body), None, "{body:?}");
        }
        assert!(parse(&"1".repeat(MAX_INT_DIGITS)).is_some());
        assert!(parse(&"1".repeat(MAX_INT_DIGITS + 1)).is_none());
        assert!(parse(&format!("{}.5", "1".repeat(MAX_INT_DIGITS + 1))).is_some());
    }

    #[test]
    fn nesting_is_only_limited_by_the_body() {
        let depth = 500_000;
        let nested = "[".repeat(depth) + &"]".repeat(depth);
        assert!(parse(&nested).is_some());
        assert!(parse(&nested[1..]).is_none());
        assert!(parse(&nested[..depth]).is_none());
    }
}
