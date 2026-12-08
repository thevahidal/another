use serde::Deserialize;

use crate::scalar::{Kind, Literal};

#[derive(Deserialize)]
pub struct App {
    pub version: u32,
    pub routes: Vec<Route>,
}

#[derive(Deserialize)]
pub struct Route {
    pub method: String,
    pub path: String,
    pub inputs: Vec<Input>,
    pub queries: Vec<Query>,
    pub code: Vec<Statement>,
}

#[derive(Deserialize)]
pub struct Query {
    pub sql: String,
    pub mode: Mode,
    pub args: Vec<Operand>,
}

#[derive(Deserialize)]
pub struct Input {
    #[serde(rename = "in")]
    pub source: Source,
    pub name: String,
    #[serde(rename = "type")]
    pub kind: Kind,
    pub nullable: bool,
    pub required: bool,
    pub default: Option<Literal>,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    Path,
    Query,
    Body,
}

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    One,
    All,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Statement {
    If {
        #[serde(flatten)]
        condition: Condition,
        then: Vec<Statement>,
    },
    Return {
        status: u16,
        headers: Vec<(String, String)>,
        body: Vec<Part>,
    },
}

#[derive(Deserialize)]
#[serde(untagged)]
pub enum Condition {
    Compare {
        left: Operand,
        op: Operator,
        right: Operand,
    },
    IsNone {
        is_none: Nullable,
        negate: bool,
    },
}

#[derive(Clone, Copy, Deserialize, PartialEq)]
pub enum Operator {
    #[serde(rename = "==")]
    Equal,
    #[serde(rename = "!=")]
    NotEqual,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Operand {
    Param(String),
    Input(usize),
    Lit(Literal),
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Nullable {
    Query(usize),
    Input(usize),
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Part {
    /// Already JSON.
    Lit(String),
    Param(String),
    Input(usize),
    Query(usize),
}
