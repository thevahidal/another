use serde::{Deserialize, Deserializer};

use crate::data::{Kind, Literal};

pub type Headers = Vec<(String, String)>;

#[derive(Deserialize)]
pub struct App {
    pub version: u32,
    pub types: Vec<Dataclass>,
    pub routes: Vec<Route>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct Dataclass {
    pub name: String,
    pub fields: Vec<(String, Type)>,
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
    /// Only in 0.4 handlers.
    #[serde(default)]
    pub queries: Vec<Query>,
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
}

#[derive(Deserialize)]
pub struct Query {
    pub sql: String,
    pub mode: Mode,
    pub args: Vec<Argument>,
}

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// The row, or null without one.
    Maybe,
    Many,
}

#[derive(Clone, Deserialize)]
pub struct Fetch {
    pub local: usize,
    pub mode: Mode,
    pub row: Type,
    pub sql: String,
    pub args: Vec<TypedArgument>,
    /// The file and line.
    pub at: String,
    /// The answer when `maybe` has no row or `many` an empty list.
    #[serde(default)]
    pub missing: Option<Missing>,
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

#[derive(Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Argument {
    Input(usize),
    Lit(Literal),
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
    /// Only in 0.4 handlers.
    Respond {
        status: u16,
        headers: Headers,
        body: Vec<Expression>,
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
    /// The result of a query. Only in 0.4 handlers.
    Query(usize),
    /// Text that is already JSON. Only in 0.4 handlers.
    Json(String),
}
