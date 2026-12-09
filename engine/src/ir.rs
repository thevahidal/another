use serde::{Deserialize, Deserializer};

use crate::checks::Check;
use crate::data::{Kind, Literal};

pub type Headers = Vec<(String, String)>;

#[derive(Deserialize)]
pub struct App {
    pub version: u32,
    pub types: Vec<Dataclass>,
    pub routes: Vec<Route>,
    /// The tables of the models, for the native database.
    #[serde(default)]
    pub schema: Vec<TableDef>,
}

#[derive(Clone, Deserialize)]
pub struct TableDef {
    pub name: String,
    pub key: Option<String>,
    pub columns: Vec<ColumnDef>,
}

#[derive(Clone, Deserialize)]
pub struct ColumnDef {
    pub name: String,
    #[serde(rename = "type")]
    pub kind: Type,
    /// What a row gets when it does not say, if the model says.
    #[serde(default)]
    pub default: Option<serde_json::Value>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(from = "RawDataclass")]
pub struct Dataclass {
    pub name: String,
    pub fields: Vec<(String, Type)>,
    /// What a missing field of an input becomes. Without one, it is required.
    pub defaults: Vec<Option<Literal>>,
    /// What a field of an input must satisfy.
    pub checks: Vec<Option<Check>>,
}

#[derive(Deserialize)]
struct RawDataclass {
    name: String,
    fields: Vec<RawField>,
    #[serde(default)]
    checks: Vec<Option<Check>>,
}

#[derive(Deserialize)]
struct RawField(
    String,
    Type,
    #[serde(default, deserialize_with = "some")] Option<Literal>,
);

impl From<RawDataclass> for Dataclass {
    fn from(raw: RawDataclass) -> Self {
        let (fields, defaults): (Vec<(String, Type)>, Vec<Option<Literal>>) = raw
            .fields
            .into_iter()
            .map(|RawField(name, kind, default)| ((name, kind), default))
            .unzip();
        let mut checks = raw.checks;
        checks.resize(fields.len(), None);
        Dataclass {
            name: raw.name,
            fields,
            defaults,
            checks,
        }
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Type {
    Optional(Box<Type>),
    List(Box<Type>),
    /// The index of a dataclass.
    #[serde(rename = "type")]
    Dataclass(usize),
    #[serde(untagged)]
    Scalar(Kind),
}

impl Type {
    /// The kind and whether it may be null, for `str`, `int`, `bool` and their optionals.
    pub fn scalar(&self) -> Option<(Kind, bool)> {
        match self {
            Type::Scalar(kind) => Some((*kind, false)),
            Type::Optional(inner) => inner
                .scalar()
                .filter(|(_, nullable)| !nullable)
                .map(|(kind, _)| (kind, true)),
            _ => None,
        }
    }

    pub fn check(&self, dataclasses: &[Dataclass]) -> Result<(), String> {
        match self {
            Type::Scalar(_) => Ok(()),
            Type::Optional(inner) | Type::List(inner) => inner.check(dataclasses),
            Type::Dataclass(index) if *index < dataclasses.len() => Ok(()),
            Type::Dataclass(index) => Err(format!("unknown type {index}")),
        }
    }
}

#[derive(Deserialize)]
pub struct Route {
    pub method: String,
    pub path: String,
    #[serde(default = "ok")]
    pub status: u16,
    #[serde(default)]
    pub headers: Headers,
    pub inputs: Vec<Input>,
    /// How many locals the code uses.
    #[serde(default)]
    pub locals: usize,
    pub code: Vec<Statement>,
}

fn ok() -> u16 {
    200
}

#[derive(Clone, Deserialize)]
pub struct Input {
    #[serde(rename = "in")]
    pub source: Source,
    pub name: String,
    #[serde(rename = "type")]
    pub kind: Type,
    /// The input is required without one.
    #[serde(default, deserialize_with = "some")]
    pub default: Option<Literal>,
    #[serde(default)]
    pub check: Option<Check>,
}

/// Makes a `null` different from a missing key.
fn some<'de, D: Deserializer<'de>>(deserializer: D) -> Result<Option<Literal>, D::Error> {
    Literal::deserialize(deserializer).map(Some)
}

#[derive(Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Path,
    Query,
    Body,
    Header,
    Cookie,
    /// The token of an `authorization: Bearer ...` header.
    Bearer,
}

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// The row, or null without one.
    Maybe,
    Many,
    /// The number of changed rows.
    Execute,
}

#[derive(Clone, Deserialize)]
pub struct Fetch {
    pub local: usize,
    pub mode: Mode,
    /// Missing for `execute`.
    pub row: Option<Type>,
    pub sql: String,
    /// What the native database runs, for a call on a Model.
    #[serde(default)]
    pub plan: Option<crate::native::Plan>,
    pub args: Vec<TypedArgument>,
    /// The file and line.
    pub at: String,
    /// The answer when `maybe` has no row or `many` an empty list.
    #[serde(default)]
    pub missing: Option<Missing>,
    /// Runs `execute` once for each item.
    #[serde(default)]
    pub each: Option<Each>,
}

#[derive(Clone, Deserialize)]
pub struct Each {
    pub list: Expression,
    /// Where each item is kept while its arguments are computed.
    pub local: usize,
}

#[derive(Clone, Deserialize)]
pub struct Missing {
    pub status: u16,
    pub message: String,
}

#[derive(Clone, Deserialize)]
pub struct TypedArgument {
    pub value: Expression,
    #[serde(rename = "type")]
    pub kind: Type,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Statement {
    Let {
        local: usize,
        value: Expression,
    },
    Fetch(Vec<Fetch>),
    If {
        condition: Expression,
        then: Vec<Statement>,
        #[serde(default, rename = "else")]
        otherwise: Vec<Statement>,
    },
    /// `None` is a response without a body.
    Return(Option<Expression>),
    Abort {
        status: u16,
        message: String,
    },
}

#[derive(Clone, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Expression {
    Input(usize),
    Local(usize),
    Lit(Literal),
    New {
        #[serde(rename = "type")]
        dataclass: usize,
        values: Vec<Expression>,
    },
    List(Vec<Expression>),
    /// A field of a dataclass, by index.
    Field(Box<Expression>, usize),
    #[serde(rename = "==")]
    Equal(Box<[Expression; 2]>),
    #[serde(rename = "!=")]
    NotEqual(Box<[Expression; 2]>),
    Not(Box<Expression>),
    IsNone(Box<Expression>),
    And(Box<[Expression; 2]>),
    Or(Box<[Expression; 2]>),
    /// The condition, the value if it holds and the value if not.
    If(Box<[Expression; 3]>),
    #[serde(rename = "<")]
    Less(Box<[Expression; 2]>),
    #[serde(rename = "<=")]
    LessOrEqual(Box<[Expression; 2]>),
    #[serde(rename = ">")]
    Greater(Box<[Expression; 2]>),
    #[serde(rename = ">=")]
    GreaterOrEqual(Box<[Expression; 2]>),
    #[serde(rename = "+")]
    Add(Box<[Expression; 2]>),
    #[serde(rename = "-")]
    Subtract(Box<[Expression; 2]>),
    #[serde(rename = "*")]
    Multiply(Box<[Expression; 2]>),
    #[serde(rename = "//")]
    Divide(Box<[Expression; 2]>),
    #[serde(rename = "%")]
    Remainder(Box<[Expression; 2]>),
    Min(Box<[Expression; 2]>),
    Max(Box<[Expression; 2]>),
    Len(Box<Expression>),
}
