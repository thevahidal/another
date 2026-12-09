use serde::Deserialize;

/// What the compiler asks of the native database, instead of SQL. `arg` is a position in the query's arguments.
#[derive(Clone, Debug, Deserialize)]
#[serde(tag = "op", rename_all = "lowercase")]
pub enum Plan {
    Select {
        table: String,
        columns: Vec<String>,
        #[serde(default)]
        filter: Option<Cond>,
        #[serde(default)]
        order: Vec<Order>,
        #[serde(default)]
        limit: Option<Count>,
        #[serde(default)]
        offset: Option<Count>,
    },
    Count {
        table: String,
        #[serde(default)]
        filter: Option<Cond>,
    },
    Insert {
        table: String,
        set: Vec<(String, usize)>,
        returning: Vec<String>,
    },
    Update {
        table: String,
        set: Vec<(String, usize)>,
        #[serde(default)]
        filter: Option<Cond>,
    },
    Delete {
        table: String,
        #[serde(default)]
        filter: Option<Cond>,
    },
}

#[derive(Clone, Debug, Deserialize)]
#[serde(tag = "c", rename_all = "lowercase")]
pub enum Cond {
    And {
        of: Vec<Cond>,
    },
    Or {
        of: Vec<Cond>,
    },
    Not {
        of: Box<Cond>,
    },
    Cmp {
        col: String,
        op: Op,
        arg: usize,
    },
    Null {
        col: String,
        #[serde(rename = "not")]
        negated: bool,
    },
    Flag {
        col: String,
    },
    ArgNull {
        arg: usize,
    },
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Op {
    Eq,
    Ne,
    Lt,
    Le,
    Gt,
    Ge,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Order {
    pub col: String,
    pub desc: bool,
}

#[derive(Clone, Copy, Debug, Deserialize)]
#[serde(untagged)]
pub enum Count {
    Arg { arg: usize },
    Value { value: usize },
}
