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
    pub code: Vec<Statement>,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Statement {
    If {
        left: Text,
        op: Operator,
        right: Text,
        then: Vec<Statement>,
    },
    Return {
        status: u16,
        headers: Vec<(String, String)>,
        body: Vec<Text>,
    },
}

#[derive(Deserialize)]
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
