use std::cmp::Ordering;
use std::error::Error;

use bytes::BytesMut;
use serde::Deserialize;
use tokio_postgres::types::{FromSql, IsNull, ToSql, Type};

use crate::ir::Dataclass;
use crate::json;

type AnyError = Box<dyn Error + Sync + Send>;

/// A value in a handler, or a database column.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Data<'a> {
    Null,
    Bool(bool),
    Int(i64),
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

    /// As in Python.
    pub fn is_true(&self) -> bool {
        !matches!(
            self,
            Data::Null | Data::Bool(false) | Data::Int(0) | Data::Text("") | Data::List([])
        )
    }

    // `None` below is an overflow, a division by zero or a wrong type.

    pub fn compare(self, other: Self) -> Option<Ordering> {
        match (self, other) {
            (Data::Int(left), Data::Int(right)) => Some(left.cmp(&right)),
            (Data::Text(left), Data::Text(right)) => Some(left.cmp(right)),
            _ => None,
        }
    }

    pub fn calculate(self, other: Self, operation: fn(i64, i64) -> Option<i64>) -> Option<Self> {
        match (self, other) {
            (Data::Int(left), Data::Int(right)) => operation(left, right).map(Data::Int),
            _ => None,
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
    Text(String),
}

impl Literal {
    pub fn scalar(&self) -> Data<'_> {
        match self {
            Literal::Null => Data::Null,
            Literal::Bool(value) => Data::Bool(*value),
            Literal::Int(value) => Data::Int(*value),
            Literal::Text(value) => Data::Text(value),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Str,
    Int,
    Bool,
}

impl Kind {
    pub fn name(self) -> &'static str {
        match self {
            Kind::Str => "str",
            Kind::Int => "int",
            Kind::Bool => "bool",
        }
    }

    pub fn accepts(self, scalar: Data) -> bool {
        matches!(
            (self, scalar),
            (Kind::Str, Data::Text(_)) | (Kind::Int, Data::Int(_)) | (Kind::Bool, Data::Bool(_))
        )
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
        }
    }

    /// Whether Postgres can take this kind where it expects `expected`.
    pub fn fits(self, expected: &Type) -> bool {
        match self {
            Kind::Str => true,
            Kind::Int => [Type::INT2, Type::INT4, Type::INT8].contains(expected),
            Kind::Bool => *expected == Type::BOOL,
        }
    }
}

pub fn is_supported(kind: &Type) -> bool {
    [
        Type::BOOL,
        Type::INT2,
        Type::INT4,
        Type::INT8,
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
}
