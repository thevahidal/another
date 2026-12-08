use std::error::Error;

use bytes::BytesMut;
use serde::Deserialize;
use tokio_postgres::types::{FromSql, IsNull, ToSql, Type};

use crate::json;

type AnyError = Box<dyn Error + Sync + Send>;

/// A path param, input, literal or database column.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Scalar<'a> {
    Null,
    Bool(bool),
    Int(i64),
    Text(&'a str),
}

impl Scalar<'_> {
    /// Whether `data or {}` in Python would give `{}`.
    pub fn is_falsy(&self) -> bool {
        matches!(
            self,
            Scalar::Null | Scalar::Bool(false) | Scalar::Int(0) | Scalar::Text("")
        )
    }

    pub fn write_json(&self, output: &mut Vec<u8>) {
        match self {
            Scalar::Null => output.extend_from_slice(b"null"),
            Scalar::Bool(true) => output.extend_from_slice(b"true"),
            Scalar::Bool(false) => output.extend_from_slice(b"false"),
            Scalar::Int(number) => {
                output.extend_from_slice(itoa::Buffer::new().format(*number).as_bytes());
            }
            Scalar::Text(text) => json::write_string(output, text),
        }
    }

    pub fn converts_to(&self, expected: &Type) -> bool {
        self.to_sql(expected, &mut BytesMut::new()).is_ok()
    }
}

/// A scalar from the IR.
#[derive(Deserialize)]
#[serde(untagged)]
pub enum Literal {
    Bool(bool),
    Int(i64),
    Text(String),
}

impl Literal {
    pub fn scalar(&self) -> Scalar<'_> {
        match self {
            Literal::Bool(value) => Scalar::Bool(*value),
            Literal::Int(value) => Scalar::Int(*value),
            Literal::Text(value) => Scalar::Text(value),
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

    pub fn accepts(self, scalar: Scalar) -> bool {
        matches!(
            (self, scalar),
            (Kind::Str, Scalar::Text(_))
                | (Kind::Int, Scalar::Int(_))
                | (Kind::Bool, Scalar::Bool(_))
        )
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

impl<'a> FromSql<'a> for Scalar<'a> {
    fn from_sql(kind: &Type, raw: &'a [u8]) -> Result<Self, AnyError> {
        Ok(match *kind {
            Type::BOOL => Scalar::Bool(bool::from_sql(kind, raw)?),
            Type::INT2 => Scalar::Int(i16::from_sql(kind, raw)?.into()),
            Type::INT4 => Scalar::Int(i32::from_sql(kind, raw)?.into()),
            Type::INT8 => Scalar::Int(i64::from_sql(kind, raw)?),
            _ => Scalar::Text(<&str>::from_sql(kind, raw)?),
        })
    }

    fn from_sql_null(_: &Type) -> Result<Self, AnyError> {
        Ok(Scalar::Null)
    }

    fn accepts(kind: &Type) -> bool {
        is_supported(kind)
    }
}

/// Text is converted to whatever type Postgres expects.
impl ToSql for Scalar<'_> {
    fn to_sql(&self, kind: &Type, output: &mut BytesMut) -> Result<IsNull, AnyError> {
        match (*self, kind.clone()) {
            (Scalar::Null, _) => Ok(IsNull::Yes),
            (Scalar::Bool(value), Type::BOOL) => value.to_sql(kind, output),
            (Scalar::Int(value), Type::INT2) => i16::try_from(value)?.to_sql(kind, output),
            (Scalar::Int(value), Type::INT4) => i32::try_from(value)?.to_sql(kind, output),
            (Scalar::Int(value), Type::INT8) => value.to_sql(kind, output),
            (Scalar::Text(text), Type::BOOL) => parse_bool(text)?.to_sql(kind, output),
            (Scalar::Text(text), Type::INT2) => text.parse::<i16>()?.to_sql(kind, output),
            (Scalar::Text(text), Type::INT4) => text.parse::<i32>()?.to_sql(kind, output),
            (Scalar::Text(text), Type::INT8) => text.parse::<i64>()?.to_sql(kind, output),
            (Scalar::Text(text), _) if !text.contains('\0') => text.to_sql(kind, output),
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
                Scalar::Text(text).converts_to(&kind),
                expected,
                "{text:?} as {kind}"
            );
        }
    }

    #[test]
    fn converts_typed_inputs() {
        let cases = [
            (Scalar::Int(32767), Type::INT2, true),
            (Scalar::Int(32768), Type::INT2, false),
            (Scalar::Int(1 << 31), Type::INT4, false),
            (Scalar::Int(i64::MIN), Type::INT8, true),
            (Scalar::Null, Type::INT4, true),
            (Scalar::Null, Type::TEXT, true),
            (Scalar::Bool(true), Type::BOOL, true),
            (Scalar::Bool(true), Type::TEXT, false),
            (Scalar::Int(1), Type::TEXT, false),
        ];
        for (scalar, kind, expected) in cases {
            assert_eq!(scalar.converts_to(&kind), expected, "{scalar:?} as {kind}");
        }
    }
}
