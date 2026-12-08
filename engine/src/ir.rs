use serde::Deserialize;

#[derive(Deserialize)]
pub struct App {
    pub version: u32,
    pub routes: Vec<Route>,
}

#[derive(Deserialize)]
pub struct Route {
    pub method: String,
    pub path: String,
    pub queries: Vec<Query>,
    pub code: Vec<Statement>,
}

#[derive(Deserialize)]
pub struct Query {
    pub sql: String,
    pub mode: Mode,
    pub args: Vec<Text>,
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
        left: Text,
        op: Operator,
        right: Text,
    },
    IsNone {
        is_none: usize,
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
pub enum Text {
    Param(String),
    Lit(String),
}

#[derive(Deserialize)]
#[serde(untagged)]
pub enum Part {
    Text(Text),
    Query { query: usize },
}
