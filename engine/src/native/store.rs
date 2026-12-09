use std::cmp::Ordering;
use std::collections::{BTreeMap, HashMap};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};

use serde::{Deserialize, Serialize};

use super::plan::{Cond, Count, Op, Order, Plan};
use crate::data::Kind;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Text(String),
    Date(i64),
    DateTime(i64),
    Uuid([u8; 16]),
    Decimal(String),
}

impl Value {
    /// `None` when SQL would say "unknown": a null, or two kinds that do not compare.
    fn compare(&self, other: &Value) -> Option<Ordering> {
        match (self, other) {
            (Value::Bool(a), Value::Bool(b)) => Some(a.cmp(b)),
            (Value::Int(a), Value::Int(b)) => Some(a.cmp(b)),
            (Value::Float(a), Value::Float(b)) => a.partial_cmp(b),
            (Value::Int(a), Value::Float(b)) => (*a as f64).partial_cmp(b),
            (Value::Float(a), Value::Int(b)) => a.partial_cmp(&(*b as f64)),
            (Value::Text(a), Value::Text(b)) => Some(a.cmp(b)),
            (Value::Date(a), Value::Date(b)) | (Value::DateTime(a), Value::DateTime(b)) => {
                Some(a.cmp(b))
            }
            (Value::Uuid(a), Value::Uuid(b)) => Some(a.cmp(b)),
            _ => None,
        }
    }

    /// Nulls last, like Postgres when ascending.
    fn sort_order(&self, other: &Value) -> Ordering {
        match (self, other) {
            (Value::Null, Value::Null) => Ordering::Equal,
            (Value::Null, _) => Ordering::Greater,
            (_, Value::Null) => Ordering::Less,
            _ => self.compare(other).unwrap_or(Ordering::Equal),
        }
    }
}

/// A primary key, in the order of the table.
#[derive(Clone, Debug, PartialEq)]
struct Key(Value);

impl Eq for Key {}

impl PartialOrd for Key {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Key {
    fn cmp(&self, other: &Self) -> Ordering {
        self.0.sort_order(&other.0)
    }
}

pub enum Failure {
    /// A key that exists already.
    Conflict,
    Invalid,
    Internal(String),
}

pub struct Column {
    pub name: String,
    pub kind: Kind,
    pub nullable: bool,
}

pub struct Table {
    pub name: String,
    pub columns: Vec<Column>,
    pub key: usize,
    rows: BTreeMap<Key, Vec<Value>>,
    next_id: i64,
}

impl Table {
    pub fn new(name: String, columns: Vec<Column>, key: usize) -> Self {
        Table {
            name,
            columns,
            key,
            rows: BTreeMap::new(),
            next_id: 1,
        }
    }

    pub fn column(&self, name: &str) -> Option<usize> {
        self.columns.iter().position(|column| column.name == name)
    }

    /// What decides whether a file belongs to this table.
    fn signature(&self) -> String {
        let columns: Vec<String> = self
            .columns
            .iter()
            .enumerate()
            .map(|(index, column)| {
                let key = if index == self.key { " key" } else { "" };
                let null = if column.nullable { "?" } else { "" };
                format!("{} {}{}{}", column.name, column.kind.name(), null, key)
            })
            .collect();
        format!("{}({})", self.name, columns.join(", "))
    }

    fn put(&mut self, row: Vec<Value>) {
        if let Value::Int(id) = row[self.key] {
            self.next_id = self.next_id.max(id.saturating_add(1));
        }
        self.rows.insert(Key(row[self.key].clone()), row);
    }
}

/// One change, as it is written to the log.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Change {
    Insert { table: String, row: Vec<Value> },
    Update { table: String, row: Vec<Value> },
    Delete { table: String, key: Value },
}

#[derive(Deserialize)]
struct Commit {
    changes: Vec<Change>,
}

#[derive(Serialize)]
struct CommitRef<'a> {
    changes: &'a [Change],
}

enum Undo {
    Remove { table: String, key: Value },
    Restore { table: String, row: Vec<Value> },
}

/// The changes of one handler, which can be undone until they are committed.
#[derive(Default)]
pub struct Transaction {
    changes: Vec<Change>,
    undo: Vec<Undo>,
}

pub struct Store {
    tables: HashMap<String, Table>,
    log: Option<File>,
}

impl Store {
    /// `path` is the log file, or `None` for a store that lives in memory.
    pub fn open(path: Option<&str>, tables: Vec<Table>) -> Result<Self, String> {
        let signature: Vec<String> = {
            let mut all: Vec<String> = tables.iter().map(Table::signature).collect();
            all.sort();
            all
        };
        let mut store = Store {
            tables: tables.into_iter().map(|t| (t.name.clone(), t)).collect(),
            log: None,
        };
        let Some(path) = path else {
            return Ok(store);
        };
        let header = serde_json::json!({ "tables": signature }).to_string();

        let mut text = String::new();
        let existing = match File::open(path) {
            Ok(mut file) => {
                file.read_to_string(&mut text)
                    .map_err(|error| format!("cannot read {path}: {error}"))?;
                !text.is_empty()
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
            Err(error) => return Err(format!("cannot open {path}: {error}")),
        };

        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(path)
            .map_err(|error| format!("cannot open {path}: {error}"))?;
        // A second process writing the same file would corrupt it. The lock ends with the process.
        file.try_lock().map_err(|_| {
            format!(
                "{path} is open in another process: the native database has one server at a time"
            )
        })?;
        if !existing {
            writeln!(file, "{header}")
                .and_then(|()| file.sync_data())
                .map_err(|error| format!("cannot write {path}: {error}"))?;
        } else {
            let good = store.replay(&text, &header, path)?;
            // A write that stopped halfway is not a commit.
            if good < text.len() {
                file.set_len(good as u64)
                    .and_then(|()| file.sync_data())
                    .map_err(|error| format!("cannot repair {path}: {error}"))?;
            }
        }
        store.log = Some(file);
        Ok(store)
    }

    /// Returns how many bytes are whole commits.
    fn replay(&mut self, text: &str, header: &str, path: &str) -> Result<usize, String> {
        let mut good = 0;
        let mut lines = text.split_inclusive('\n');
        let first = lines.next().unwrap_or("");
        if first.trim_end() != header {
            return Err(format!(
                "{path} was made for other tables than the models now say, and the native \
                 database cannot change tables yet: use a new file, or write the migration"
            ));
        }
        good += first.len();
        let rest: Vec<&str> = lines.collect();
        for (number, line) in rest.iter().enumerate() {
            let is_last = number + 1 == rest.len();
            let commit = line
                .strip_suffix('\n')
                .and_then(|line| serde_json::from_str::<Commit>(line).ok());
            match commit {
                Some(commit) => {
                    for change in commit.changes {
                        self.apply(change)?;
                    }
                    good += line.len();
                }
                None if is_last => break,
                None => return Err(format!("{path} is damaged at commit {}", number + 1)),
            }
        }
        Ok(good)
    }

    fn apply(&mut self, change: Change) -> Result<(), String> {
        let missing =
            |table: &str| format!("the log names the table {table:?}, which does not exist");
        match change {
            Change::Insert { table, row } | Change::Update { table, row } => {
                let found = self.tables.get_mut(&table).ok_or_else(|| missing(&table))?;
                if row.len() != found.columns.len() {
                    return Err(format!("the log has a row of the wrong size for {table}"));
                }
                found.put(row);
            }
            Change::Delete { table, key } => {
                let found = self.tables.get_mut(&table).ok_or_else(|| missing(&table))?;
                found.rows.remove(&Key(key));
            }
        }
        Ok(())
    }

    pub fn table(&self, name: &str) -> Option<&Table> {
        self.tables.get(name)
    }

    /// Writes the changes of a transaction and waits until the disk has them. If it cannot, they are undone.
    pub fn commit(&mut self, transaction: Transaction) -> Result<(), String> {
        if transaction.changes.is_empty() {
            return Ok(());
        }
        let written = match &mut self.log {
            None => Ok(()),
            Some(file) => serde_json::to_string(&CommitRef {
                changes: &transaction.changes,
            })
            .map_err(|error| error.to_string())
            .and_then(|mut line| {
                line.push('\n');
                file.write_all(line.as_bytes())
                    .and_then(|()| file.sync_data())
                    .map_err(|error| format!("cannot write the log: {error}"))
            }),
        };
        if written.is_err() {
            self.rollback(transaction);
        }
        written
    }

    pub fn rollback(&mut self, transaction: Transaction) {
        for undo in transaction.undo.into_iter().rev() {
            match undo {
                Undo::Remove { table, key } => {
                    if let Some(table) = self.tables.get_mut(&table) {
                        table.rows.remove(&Key(key));
                    }
                }
                Undo::Restore { table, row } => {
                    if let Some(table) = self.tables.get_mut(&table) {
                        table.put(row);
                    }
                }
            }
        }
    }

    /// Runs a plan that only reads.
    pub fn read(&self, plan: &Plan, args: &[Value]) -> Result<Vec<Vec<Value>>, Failure> {
        match plan {
            Plan::Select {
                table,
                columns,
                filter,
                order,
                limit,
                offset,
            } => {
                let table = self.find(table)?;
                let mut rows = matching(table, filter.as_ref(), args)?;
                if !order.is_empty() {
                    sort(table, &mut rows, order)?;
                }
                let skip = count(*offset, args)?.unwrap_or(0);
                let take = count(*limit, args)?.unwrap_or(usize::MAX);
                let indexes = indexes(table, columns)?;
                Ok(rows
                    .into_iter()
                    .skip(skip)
                    .take(take)
                    .map(|row| indexes.iter().map(|&index| row[index].clone()).collect())
                    .collect())
            }
            Plan::Count { table, filter } => {
                let table = self.find(table)?;
                let rows = matching(table, filter.as_ref(), args)?;
                Ok(vec![vec![Value::Int(rows.len() as i64)]])
            }
            _ => Err(Failure::Internal("a write ran as a read".to_string())),
        }
    }

    /// Runs a plan that writes, or reads, in a transaction. Returns the rows, and how many changed.
    pub fn run(
        &mut self,
        transaction: &mut Transaction,
        plan: &Plan,
        args: &[Value],
    ) -> Result<(Vec<Vec<Value>>, u64), Failure> {
        match plan {
            Plan::Select { .. } | Plan::Count { .. } => Ok((self.read(plan, args)?, 0)),
            Plan::Insert {
                table: name,
                set,
                returning,
            } => {
                let table = self.find_mut(name)?;
                let mut row = vec![Value::Null; table.columns.len()];
                for (column, arg) in set {
                    row[table.column(column).ok_or(Failure::Invalid)?] = args[*arg].clone();
                }
                if row[table.key] == Value::Null && table.columns[table.key].kind == Kind::Int {
                    row[table.key] = Value::Int(table.next_id);
                }
                check_nulls(table, &row)?;
                let key = Key(row[table.key].clone());
                if table.rows.contains_key(&key) {
                    return Err(Failure::Conflict);
                }
                let shown = indexes(table, returning)?
                    .iter()
                    .map(|&index| row[index].clone())
                    .collect();
                transaction.undo.push(Undo::Remove {
                    table: name.clone(),
                    key: key.0,
                });
                transaction.changes.push(Change::Insert {
                    table: name.clone(),
                    row: row.clone(),
                });
                table.put(row);
                Ok((vec![shown], 1))
            }
            Plan::Update {
                table: name,
                set,
                filter,
            } => {
                let table = self.find_mut(name)?;
                let targets: Vec<Vec<Value>> = matching(table, filter.as_ref(), args)?
                    .into_iter()
                    .cloned()
                    .collect();
                let changed = targets.len() as u64;
                for old in targets {
                    let mut row = old.clone();
                    for (column, arg) in set {
                        row[table.column(column).ok_or(Failure::Invalid)?] = args[*arg].clone();
                    }
                    check_nulls(table, &row)?;
                    transaction.undo.push(Undo::Restore {
                        table: name.clone(),
                        row: old,
                    });
                    transaction.changes.push(Change::Update {
                        table: name.clone(),
                        row: row.clone(),
                    });
                    table.put(row);
                }
                Ok((Vec::new(), changed))
            }
            Plan::Delete {
                table: name,
                filter,
            } => {
                let table = self.find_mut(name)?;
                let targets: Vec<Vec<Value>> = matching(table, filter.as_ref(), args)?
                    .into_iter()
                    .cloned()
                    .collect();
                let changed = targets.len() as u64;
                for old in targets {
                    let key = old[table.key].clone();
                    table.rows.remove(&Key(key.clone()));
                    transaction.changes.push(Change::Delete {
                        table: name.clone(),
                        key,
                    });
                    transaction.undo.push(Undo::Restore {
                        table: name.clone(),
                        row: old,
                    });
                }
                Ok((Vec::new(), changed))
            }
        }
    }

    fn find(&self, name: &str) -> Result<&Table, Failure> {
        self.tables
            .get(name)
            .ok_or_else(|| Failure::Internal(format!("no table {name}")))
    }

    fn find_mut(&mut self, name: &str) -> Result<&mut Table, Failure> {
        self.tables
            .get_mut(name)
            .ok_or_else(|| Failure::Internal(format!("no table {name}")))
    }
}

fn check_nulls(table: &Table, row: &[Value]) -> Result<(), Failure> {
    for (column, value) in table.columns.iter().zip(row) {
        if *value == Value::Null && !column.nullable {
            return Err(Failure::Invalid);
        }
    }
    Ok(())
}

fn indexes(table: &Table, columns: &[String]) -> Result<Vec<usize>, Failure> {
    columns
        .iter()
        .map(|name| {
            table
                .column(name)
                .ok_or_else(|| Failure::Internal(format!("no column {name}")))
        })
        .collect()
}

fn count(count: Option<Count>, args: &[Value]) -> Result<Option<usize>, Failure> {
    match count {
        None => Ok(None),
        Some(Count::Value { value }) => Ok(Some(value)),
        Some(Count::Arg { arg }) => match args[arg] {
            Value::Int(number) if number >= 0 => Ok(Some(number as usize)),
            _ => Err(Failure::Invalid),
        },
    }
}

fn sort(table: &Table, rows: &mut [&Vec<Value>], order: &[Order]) -> Result<(), Failure> {
    let keys: Vec<(usize, bool)> = order
        .iter()
        .map(|item| {
            table
                .column(&item.col)
                .map(|index| (index, item.desc))
                .ok_or_else(|| Failure::Internal(format!("no column {}", item.col)))
        })
        .collect::<Result<_, _>>()?;
    rows.sort_by(|a, b| {
        for &(index, desc) in &keys {
            let found = a[index].sort_order(&b[index]);
            let found = if desc { found.reverse() } else { found };
            if found != Ordering::Equal {
                return found;
            }
        }
        Ordering::Equal
    });
    Ok(())
}

/// The rows that satisfy the condition, by key order. A key that is asked for is found directly.
fn matching<'a>(
    table: &'a Table,
    filter: Option<&Cond>,
    args: &[Value],
) -> Result<Vec<&'a Vec<Value>>, Failure> {
    let Some(filter) = filter else {
        return Ok(table.rows.values().collect());
    };
    let candidates: Box<dyn Iterator<Item = &Vec<Value>>> = match key_condition(table, filter) {
        Some(arg) => Box::new(table.rows.get(&Key(args[arg].clone())).into_iter()),
        None => Box::new(table.rows.values()),
    };
    let mut found = Vec::new();
    for row in candidates {
        if holds(table, filter, row, args)? == Some(true) {
            found.push(row);
        }
    }
    Ok(found)
}

/// The argument that the key must equal, if the condition says so.
fn key_condition(table: &Table, filter: &Cond) -> Option<usize> {
    match filter {
        Cond::Cmp {
            col,
            op: Op::Eq,
            arg,
        } if table.column(col) == Some(table.key) => Some(*arg),
        Cond::And { of } => of.iter().find_map(|inner| key_condition(table, inner)),
        _ => None,
    }
}

/// `None` is SQL's "unknown", which keeps a row out like false does.
fn holds(
    table: &Table,
    filter: &Cond,
    row: &[Value],
    args: &[Value],
) -> Result<Option<bool>, Failure> {
    let column = |name: &str| {
        table
            .column(name)
            .map(|index| &row[index])
            .ok_or_else(|| Failure::Internal(format!("no column {name}")))
    };
    Ok(match filter {
        Cond::And { of } => {
            let mut unknown = false;
            for inner in of {
                match holds(table, inner, row, args)? {
                    Some(false) => return Ok(Some(false)),
                    None => unknown = true,
                    Some(true) => {}
                }
            }
            if unknown { None } else { Some(true) }
        }
        Cond::Or { of } => {
            let mut unknown = false;
            for inner in of {
                match holds(table, inner, row, args)? {
                    Some(true) => return Ok(Some(true)),
                    None => unknown = true,
                    Some(false) => {}
                }
            }
            if unknown { None } else { Some(false) }
        }
        Cond::Not { of } => holds(table, of, row, args)?.map(|held| !held),
        Cond::Cmp { col, op, arg } => column(col)?.compare(&args[*arg]).map(|order| match op {
            Op::Eq => order == Ordering::Equal,
            Op::Ne => order != Ordering::Equal,
            Op::Lt => order == Ordering::Less,
            Op::Le => order != Ordering::Greater,
            Op::Gt => order == Ordering::Greater,
            Op::Ge => order != Ordering::Less,
        }),
        Cond::Null { col, negated } => Some((*column(col)? == Value::Null) != *negated),
        Cond::Flag { col } => match column(col)? {
            Value::Bool(value) => Some(*value),
            _ => None,
        },
        Cond::ArgNull { arg } => Some(args[*arg] == Value::Null),
    })
}
