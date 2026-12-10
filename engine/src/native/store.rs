use std::cmp::Ordering;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering as Atomic};

use serde::{Deserialize, Serialize};

use super::plan::{Cond, Count, Op, Order, Plan};
use crate::data::Kind;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Text(Box<str>),
    Date(i64),
    DateTime(i64),
    Uuid([u8; 16]),
    Decimal(Box<str>),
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

/// A column of a packed row, without copying its text.
enum View<'a> {
    Text(&'a str),
    Decimal(&'a str),
    Other(Value),
}

impl View<'_> {
    fn value(&self) -> Value {
        match self {
            View::Text(text) => Value::Text((*text).into()),
            View::Decimal(text) => Value::Decimal((*text).into()),
            View::Other(value) => value.clone(),
        }
    }

    fn compare(&self, other: &Value) -> Option<Ordering> {
        match (self, other) {
            (View::Text(a), Value::Text(b)) => Some((*a).cmp(&**b)),
            (View::Text(_) | View::Decimal(_), _) => None,
            (View::Other(value), _) => value.compare(other),
        }
    }
}

/// A row as bytes in one allocation: a tag and the data of each column.
#[derive(Clone)]
struct Packed(Box<[u8]>);

fn push_number(out: &mut Vec<u8>, mut number: u64) {
    while number >= 0x80 {
        out.push(number as u8 | 0x80);
        number >>= 7;
    }
    out.push(number as u8);
}

fn read_number(bytes: &[u8], at: &mut usize) -> u64 {
    let mut number = 0;
    let mut shift = 0;
    loop {
        let byte = bytes[*at];
        *at += 1;
        number |= u64::from(byte & 0x7f) << shift;
        if byte < 0x80 {
            return number;
        }
        shift += 7;
    }
}

fn zigzag(number: i64) -> u64 {
    ((number << 1) ^ (number >> 63)) as u64
}

fn unzigzag(number: u64) -> i64 {
    (number >> 1) as i64 ^ -((number & 1) as i64)
}

impl Packed {
    fn new(row: &[Value]) -> Packed {
        let mut out = Vec::with_capacity(row.len() * 4);
        for value in row {
            match value {
                Value::Null => out.push(0),
                Value::Bool(false) => out.push(1),
                Value::Bool(true) => out.push(2),
                Value::Int(number) => {
                    out.push(3);
                    push_number(&mut out, zigzag(*number));
                }
                Value::Float(number) => {
                    out.push(4);
                    out.extend_from_slice(&number.to_le_bytes());
                }
                Value::Text(text) => {
                    out.push(5);
                    push_number(&mut out, text.len() as u64);
                    out.extend_from_slice(text.as_bytes());
                }
                Value::Date(number) => {
                    out.push(6);
                    push_number(&mut out, zigzag(*number));
                }
                Value::DateTime(number) => {
                    out.push(7);
                    push_number(&mut out, zigzag(*number));
                }
                Value::Uuid(bytes) => {
                    out.push(8);
                    out.extend_from_slice(bytes);
                }
                Value::Decimal(text) => {
                    out.push(9);
                    push_number(&mut out, text.len() as u64);
                    out.extend_from_slice(text.as_bytes());
                }
            }
        }
        Packed(out.into_boxed_slice())
    }

    fn next(&self, at: &mut usize) -> View<'_> {
        let bytes = &self.0;
        let tag = bytes[*at];
        *at += 1;
        let text = |at: &mut usize| {
            let length = read_number(bytes, at) as usize;
            let found = &bytes[*at..*at + length];
            *at += length;
            // Only `new` writes these bytes, from a str.
            std::str::from_utf8(found).unwrap_or_default()
        };
        match tag {
            0 => View::Other(Value::Null),
            1 => View::Other(Value::Bool(false)),
            2 => View::Other(Value::Bool(true)),
            3 => View::Other(Value::Int(unzigzag(read_number(bytes, at)))),
            4 => {
                let mut eight = [0; 8];
                eight.copy_from_slice(&bytes[*at..*at + 8]);
                *at += 8;
                View::Other(Value::Float(f64::from_le_bytes(eight)))
            }
            5 => View::Text(text(at)),
            6 => View::Other(Value::Date(unzigzag(read_number(bytes, at)))),
            7 => View::Other(Value::DateTime(unzigzag(read_number(bytes, at)))),
            8 => {
                let mut sixteen = [0; 16];
                sixteen.copy_from_slice(&bytes[*at..*at + 16]);
                *at += 16;
                View::Other(Value::Uuid(sixteen))
            }
            _ => View::Decimal(text(at)),
        }
    }

    fn view(&self, column: usize) -> View<'_> {
        let mut at = 0;
        for _ in 0..column {
            self.next(&mut at);
        }
        self.next(&mut at)
    }

    fn get(&self, column: usize) -> Value {
        self.view(column).value()
    }

    fn unpack(&self) -> Vec<Value> {
        let mut at = 0;
        let mut row = Vec::new();
        while at < self.0.len() {
            row.push(self.next(&mut at).value());
        }
        row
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

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Column {
    pub name: String,
    pub kind: Kind,
    pub nullable: bool,
    /// What a row gets when it does not say.
    #[serde(default)]
    pub default: Option<Value>,
}

#[derive(Clone)]
pub struct Table {
    pub name: String,
    pub columns: Vec<Column>,
    pub key: usize,
    rows: BTreeMap<Key, Packed>,
    /// Column to value to the keys of the rows that have it. Nulls are not in it.
    indexes: HashMap<usize, BTreeMap<Key, BTreeSet<Key>>>,
    next_id: i64,
}

impl Table {
    pub fn new(name: String, columns: Vec<Column>, key: usize) -> Self {
        Table {
            name,
            columns,
            key,
            rows: BTreeMap::new(),
            indexes: HashMap::new(),
            next_id: 1,
        }
    }

    pub fn column(&self, name: &str) -> Option<usize> {
        self.columns.iter().position(|column| column.name == name)
    }

    fn put(&mut self, row: Vec<Value>) {
        if let Value::Int(id) = row[self.key] {
            self.next_id = self.next_id.max(id.saturating_add(1));
        }
        let key = Key(row[self.key].clone());
        self.unindex(&key);
        for (&column, index) in &mut self.indexes {
            if row[column] != Value::Null {
                index
                    .entry(Key(row[column].clone()))
                    .or_default()
                    .insert(key.clone());
            }
        }
        self.rows.insert(key, Packed::new(&row));
    }

    fn take(&mut self, key: &Key) {
        self.unindex(key);
        self.rows.remove(key);
    }

    fn unindex(&mut self, key: &Key) {
        let Some(old) = self.rows.get(key) else {
            return;
        };
        for (&column, index) in &mut self.indexes {
            let value = Key(old.get(column));
            if let Some(keys) = index.get_mut(&value) {
                keys.remove(key);
                if keys.is_empty() {
                    index.remove(&value);
                }
            }
        }
    }

    /// Finds rows by this column without reading them all.
    fn index(&mut self, column: usize) {
        if column == self.key || self.indexes.contains_key(&column) {
            return;
        }
        let mut index: BTreeMap<Key, BTreeSet<Key>> = BTreeMap::new();
        for (key, row) in &self.rows {
            let value = row.get(column);
            if value != Value::Null {
                index.entry(Key(value)).or_default().insert(key.clone());
            }
        }
        self.indexes.insert(column, index);
    }
}

/// A change of the tables, as it is written to the log.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Migration {
    CreateTable {
        name: String,
        key: String,
        columns: Vec<Column>,
    },
    AddColumn {
        table: String,
        column: Column,
    },
}

/// One change, as it is written to the log.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Change {
    Insert { table: String, row: Vec<Value> },
    Update { table: String, row: Vec<Value> },
    Delete { table: String, key: Value },
}

/// A line of the log after its header.
#[derive(Deserialize)]
#[serde(untagged)]
enum Line {
    Migrate { migrate: Vec<Migration> },
    Commit { changes: Vec<Change> },
}

#[derive(Serialize)]
struct MigrationRef<'a> {
    migrate: &'a [Migration],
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

/// Waits for the disk on behalf of every commit. Writers that wait at the same time share one flush.
pub struct Syncer {
    file: Arc<File>,
    written: AtomicU64,
    synced: AtomicU64,
    failed: AtomicBool,
    turn: tokio::sync::Mutex<()>,
}

impl Syncer {
    fn new(file: File) -> Self {
        Syncer {
            file: Arc::new(file),
            written: AtomicU64::new(0),
            synced: AtomicU64::new(0),
            failed: AtomicBool::new(false),
            turn: tokio::sync::Mutex::new(()),
        }
    }

    /// Returns when the log line with this number, and every one before it, is on the disk.
    pub async fn durable(&self, line: u64) -> Result<(), String> {
        let stopped = || {
            self.failed.load(Atomic::Acquire).then(|| {
                "the disk refused a write, so the log is no longer safe: restart the server"
                    .to_string()
            })
        };
        if let Some(problem) = stopped() {
            return Err(problem);
        }
        if self.synced.load(Atomic::Acquire) >= line {
            return Ok(());
        }
        let _turn = self.turn.lock().await;
        // A flush that failed while we waited may have been followed by one that "succeeds" without the data.
        if let Some(problem) = stopped() {
            return Err(problem);
        }
        if self.synced.load(Atomic::Acquire) >= line {
            return Ok(());
        }
        // Everything written so far goes with this flush, including lines of writers that are waiting behind us.
        let upto = self.written.load(Atomic::Acquire);
        let file = self.file.clone();
        let flushed = tokio::task::spawn_blocking(move || file.sync_data()).await;
        if !matches!(flushed, Ok(Ok(()))) {
            self.failed.store(true, Atomic::Release);
            return Err(stopped().unwrap_or_default());
        }
        self.synced.store(upto, Atomic::Release);
        Ok(())
    }
}

pub struct Store {
    tables: HashMap<String, Table>,
    log: Option<File>,
    syncer: Option<Arc<Syncer>>,
    lines: u64,
    /// A write failed and the file could not be cut back to its last whole line.
    damaged: bool,
}

const HEADER: &str = r#"{"another":"native","version":1}"#;

impl Store {
    /// `path` is the log file, or `None` for a store that lives in memory. A new store gets the tables of the
    /// models, and an old one must have them.
    pub fn open(path: Option<&str>, models: Vec<Table>) -> Result<Self, String> {
        let mut store = Store {
            tables: HashMap::new(),
            log: None,
            syncer: None,
            lines: 0,
            damaged: false,
        };
        let creates = create_all(&models);
        let Some(path) = path else {
            store.migrated(creates)?;
            return Ok(store);
        };

        let text = read(path)?;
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
        if text.is_empty() {
            writeln!(file, "{HEADER}")
                .and_then(|()| file.sync_data())
                .map_err(|error| format!("cannot write {path}: {error}"))?;
            store.log = Some(file);
            store.start_syncer()?;
            store.migrate(creates)?;
        } else {
            let good = store.replay(&text, path)?;
            // A write that stopped halfway is not a commit.
            if good < text.len() {
                file.set_len(good as u64)
                    .and_then(|()| file.sync_data())
                    .map_err(|error| format!("cannot repair {path}: {error}"))?;
            }
            store.log = Some(file);
            store.start_syncer()?;
            let differences = store.differences(&models);
            if !differences.is_empty() {
                return Err(format!(
                    "{path} does not have what the models say:\n  {}\nRun `python -m another db diff` to see the \
                     changes, and `db apply` to make them",
                    differences.join("\n  ")
                ));
            }
        }
        Ok(store)
    }

    fn start_syncer(&mut self) -> Result<(), String> {
        if let Some(file) = &self.log {
            let copy = file
                .try_clone()
                .map_err(|error| format!("cannot use the log: {error}"))?;
            self.syncer = Some(Arc::new(Syncer::new(copy)));
        }
        Ok(())
    }

    pub fn syncer(&self) -> Option<Arc<Syncer>> {
        self.syncer.clone()
    }

    /// The store of a file as it is, to read its tables. Nothing is written or locked.
    pub fn peek(path: &str) -> Result<Self, String> {
        let mut store = Store {
            tables: HashMap::new(),
            log: None,
            syncer: None,
            lines: 0,
            damaged: false,
        };
        let text = read(path)?;
        if !text.is_empty() {
            store.replay(&text, path)?;
        }
        Ok(store)
    }

    /// What the models need that the tables do not have.
    fn differences(&self, models: &[Table]) -> Vec<String> {
        let mut found = Vec::new();
        for model in models {
            let Some(table) = self.tables.get(&model.name) else {
                found.push(format!("{}: no such table", model.name));
                continue;
            };
            if table.columns[table.key].name != model.columns[model.key].name {
                found.push(format!(
                    "{}: the key is not {}",
                    model.name, model.columns[model.key].name
                ));
            }
            for column in &model.columns {
                match table
                    .column(&column.name)
                    .map(|index| &table.columns[index])
                {
                    None => found.push(format!("{}.{}: no such column", model.name, column.name)),
                    Some(have) if have.kind != column.kind || have.nullable != column.nullable => {
                        found.push(format!(
                            "{}.{}: the table has {}, the model has {}",
                            model.name,
                            column.name,
                            describe(have),
                            describe(column)
                        ));
                    }
                    Some(_) => {}
                }
            }
        }
        found
    }

    /// The tables, for `python -m another db diff`.
    pub fn schema(&self) -> serde_json::Value {
        let mut tables = serde_json::Map::new();
        for table in self.tables.values() {
            let columns: Vec<serde_json::Value> = table
                .columns
                .iter()
                .map(|column| {
                    serde_json::json!({
                        "name": column.name,
                        "type": column.kind,
                        "nullable": column.nullable,
                    })
                })
                .collect();
            tables.insert(
                table.name.clone(),
                serde_json::json!({ "key": table.columns[table.key].name, "columns": columns }),
            );
        }
        serde_json::json!({ "tables": tables })
    }

    /// Changes the tables and writes it to the log, or changes nothing.
    pub fn migrate(&mut self, changes: Vec<Migration>) -> Result<(), String> {
        if changes.is_empty() {
            return Ok(());
        }
        let backup = self.tables.clone();
        let result = self.migrated(changes.clone()).and_then(|()| {
            let line = serde_json::to_string(&MigrationRef { migrate: &changes })
                .map_err(|error| error.to_string())?;
            self.append(&line)?;
            match &self.log {
                Some(file) => file
                    .sync_data()
                    .map_err(|error| format!("cannot write the log: {error}")),
                None => Ok(()),
            }
        });
        if result.is_err() {
            self.tables = backup;
        }
        result
    }

    fn migrated(&mut self, changes: Vec<Migration>) -> Result<(), String> {
        for change in changes {
            match change {
                Migration::CreateTable { name, key, columns } => {
                    if self.tables.contains_key(&name) {
                        return Err(format!("the table {name} exists already"));
                    }
                    let index = columns
                        .iter()
                        .position(|column| column.name == key)
                        .ok_or_else(|| format!("{name} has no column {key}, its key"))?;
                    self.tables
                        .insert(name.clone(), Table::new(name, columns, index));
                }
                Migration::AddColumn { table, column } => {
                    let found = self
                        .tables
                        .get_mut(&table)
                        .ok_or_else(|| format!("no table {table}"))?;
                    if found.column(&column.name).is_some() {
                        return Err(format!("{table}.{} exists already", column.name));
                    }
                    let fill = column.default.clone().unwrap_or(Value::Null);
                    if fill == Value::Null && !column.nullable && !found.rows.is_empty() {
                        return Err(format!(
                            "{table}.{} cannot be null, and has no default for the rows that exist",
                            column.name
                        ));
                    }
                    for row in found.rows.values_mut() {
                        let mut values = row.unpack();
                        values.push(fill.clone());
                        *row = Packed::new(&values);
                    }
                    found.columns.push(column);
                }
            }
        }
        Ok(())
    }

    /// Returns how many bytes are whole lines.
    fn replay(&mut self, text: &[u8], path: &str) -> Result<usize, String> {
        let mut lines = text.split_inclusive(|byte| *byte == b'\n');
        let first = lines.next().unwrap_or(&[]);
        if first.trim_ascii_end() != HEADER.as_bytes() {
            return Err(format!("{path} is not a file of the native database"));
        }
        let mut good = first.len();
        let rest: Vec<&[u8]> = lines.collect();
        for (number, line) in rest.iter().enumerate() {
            let is_last = number + 1 == rest.len();
            let parsed = line
                .strip_suffix(b"\n")
                .and_then(|line| serde_json::from_slice::<Line>(line).ok());
            match parsed {
                Some(Line::Migrate { migrate }) => self.migrated(migrate)?,
                Some(Line::Commit { changes }) => {
                    for change in changes {
                        self.apply(change)?;
                    }
                }
                None if is_last => break,
                None => return Err(format!("{path} is damaged at commit {}", number + 1)),
            }
            good += line.len();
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
                found.take(&Key(key));
            }
        }
        Ok(())
    }

    /// Makes the table find rows by this column quickly, now and as they change.
    pub fn index(&mut self, table: &str, column: &str) {
        if let Some(found) = self.tables.get_mut(table)
            && let Some(position) = found.column(column)
        {
            found.index(position);
        }
    }

    pub fn table(&self, name: &str) -> Option<&Table> {
        self.tables.get(name)
    }

    /// Writes the changes of a transaction to the log, and returns the number of its line, for `Syncer::durable`.
    /// If it cannot write, they are undone.
    pub fn commit(&mut self, transaction: Transaction) -> Result<u64, String> {
        if transaction.changes.is_empty() {
            return Ok(0);
        }
        let written = serde_json::to_string(&CommitRef {
            changes: &transaction.changes,
        })
        .map_err(|error| error.to_string())
        .and_then(|line| self.append(&line));
        if written.is_err() {
            self.rollback(transaction);
        }
        written
    }

    /// Adds a line to the log, not yet flushed. If that fails, the file goes back to what it was, so that the
    /// next line does not follow half of this one.
    fn append(&mut self, line: &str) -> Result<u64, String> {
        let stopped = self
            .syncer
            .as_ref()
            .is_some_and(|syncer| syncer.failed.load(Atomic::Acquire));
        if self.damaged || stopped {
            return Err(
                "an earlier write failed and left the log damaged: restart the server".to_string(),
            );
        }
        let Some(file) = &mut self.log else {
            return Ok(0);
        };
        let before = file.metadata().map_err(|error| error.to_string())?.len();
        let written = file
            .write_all(line.as_bytes())
            .and_then(|()| file.write_all(b"\n"));
        if let Err(error) = written {
            if file
                .set_len(before)
                .and_then(|()| file.sync_data())
                .is_err()
            {
                self.damaged = true;
            }
            return Err(format!("cannot write the log: {error}"));
        }
        self.lines += 1;
        if let Some(syncer) = &self.syncer {
            syncer.written.store(self.lines, Atomic::Release);
        }
        Ok(self.lines)
    }

    pub fn rollback(&mut self, transaction: Transaction) {
        for undo in transaction.undo.into_iter().rev() {
            match undo {
                Undo::Remove { table, key } => {
                    if let Some(table) = self.tables.get_mut(&table) {
                        table.take(&Key(key));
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
                let skip = count(*offset, args)?.unwrap_or(0);
                let take = count(*limit, args)?.unwrap_or(usize::MAX);
                let indexes = indexes(table, columns)?;
                let by_key = match &order[..] {
                    [] => Some(false),
                    [item] if table.column(&item.col) == Some(table.key) => Some(item.desc),
                    _ => None,
                };
                let rows: Vec<&Packed> = match by_key {
                    Some(reverse) => {
                        let (rows, whole) = candidates(table, filter.as_ref(), args, reverse);
                        let mut kept = Vec::new();
                        let mut seen = 0;
                        for row in rows {
                            if kept.len() == take {
                                break;
                            }
                            let holds = whole
                                || filter
                                    .as_ref()
                                    .map_or(Ok(Some(true)), |f| holds(table, f, row, args))?
                                    == Some(true);
                            if holds {
                                seen += 1;
                                if seen > skip {
                                    kept.push(row);
                                }
                            }
                        }
                        kept
                    }
                    None => {
                        let mut rows = matching(table, filter.as_ref(), args)?;
                        sort(table, &mut rows, order)?;
                        rows.into_iter().skip(skip).take(take).collect()
                    }
                };
                Ok(rows
                    .into_iter()
                    .map(|row| indexes.iter().map(|&index| row.get(index)).collect())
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
                let mut row: Vec<Value> = table
                    .columns
                    .iter()
                    .map(|column| column.default.clone().unwrap_or(Value::Null))
                    .collect();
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
                    .map(Packed::unpack)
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
                    .map(Packed::unpack)
                    .collect();
                let changed = targets.len() as u64;
                for old in targets {
                    let key = old[table.key].clone();
                    table.take(&Key(key.clone()));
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

fn sort(table: &Table, rows: &mut [&Packed], order: &[Order]) -> Result<(), Failure> {
    let keys: Vec<(usize, bool)> = order
        .iter()
        .map(|item| {
            table
                .column(&item.col)
                .map(|index| (index, item.desc))
                .ok_or_else(|| Failure::Internal(format!("no column {}", item.col)))
        })
        .collect::<Result<_, _>>()?;
    let width = keys.len();
    let flat: Vec<Value> = rows
        .iter()
        .flat_map(|row| keys.iter().map(|&(index, _)| row.get(index)))
        .collect();
    let mut order: Vec<usize> = (0..rows.len()).collect();
    order.sort_by(|&a, &b| {
        for (position, &(_, desc)) in keys.iter().enumerate() {
            let found = flat[a * width + position].sort_order(&flat[b * width + position]);
            let found = if desc { found.reverse() } else { found };
            if found != Ordering::Equal {
                return found;
            }
        }
        Ordering::Equal
    });
    let sorted: Vec<&Packed> = order.into_iter().map(|index| rows[index]).collect();
    rows.copy_from_slice(&sorted);
    Ok(())
}

type Candidates<'a> = Box<dyn DoubleEndedIterator<Item = &'a Packed> + 'a>;

/// Rows that may satisfy the condition, in key order, and whether they all do.
fn candidates<'a>(
    table: &'a Table,
    filter: Option<&Cond>,
    args: &[Value],
    reverse: bool,
) -> (Candidates<'a>, bool) {
    let Some(filter) = filter else {
        return (ordered(Box::new(table.rows.values()), reverse), true);
    };
    if let Some(arg) = key_condition(table, filter) {
        let row = table.rows.get(&Key(args[arg].clone()));
        return (Box::new(row.into_iter()), is_equality(table, filter, args));
    }
    if let Some((index, arg)) = index_condition(table, filter, args) {
        let rows: Candidates = match index.get(&Key(args[arg].clone())) {
            Some(keys) => ordered(
                Box::new(keys.iter().filter_map(|key| table.rows.get(key))),
                reverse,
            ),
            None => Box::new(std::iter::empty()),
        };
        return (rows, is_equality(table, filter, args));
    }
    (ordered(Box::new(table.rows.values()), reverse), false)
}

fn ordered<'a>(rows: Candidates<'a>, reverse: bool) -> Candidates<'a> {
    if reverse { Box::new(rows.rev()) } else { rows }
}

/// Whether the condition is nothing but the comparison that found the rows, with an
/// argument of the column's own kind. Any other kind goes through `holds`, which refuses it.
fn is_equality(table: &Table, filter: &Cond, args: &[Value]) -> bool {
    let (col, arg) = match filter {
        Cond::Cmp {
            col,
            op: Op::Eq,
            arg,
        } => (col, arg),
        Cond::Or { of } => match &of[..] {
            [
                Cond::ArgNull { arg: given },
                Cond::Cmp {
                    col,
                    op: Op::Eq,
                    arg,
                },
            ] if args[*given] != Value::Null => (col, arg),
            _ => return false,
        },
        _ => return false,
    };
    let Some(column) = table.column(col) else {
        return false;
    };
    matches!(
        (table.columns[column].kind, &args[*arg]),
        (Kind::Int, Value::Int(_))
            | (Kind::Str, Value::Text(_))
            | (Kind::Bool, Value::Bool(_))
            | (Kind::Date, Value::Date(_))
            | (Kind::Datetime, Value::DateTime(_))
            | (Kind::Uuid, Value::Uuid(_))
    ) || matches!((table.columns[column].kind, &args[*arg]), (Kind::Float, Value::Float(number)) if !number.is_nan())
}

/// The rows that satisfy the condition, by key order. A key that is asked for is found directly.
fn matching<'a>(
    table: &'a Table,
    filter: Option<&Cond>,
    args: &[Value],
) -> Result<Vec<&'a Packed>, Failure> {
    let (rows, whole) = candidates(table, filter, args, false);
    let Some(filter) = filter.filter(|_| !whole) else {
        return Ok(rows.collect());
    };
    let mut found = Vec::new();
    for row in rows {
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

/// An index and the argument that its column must equal, if the condition says so.
fn index_condition<'a>(
    table: &'a Table,
    filter: &Cond,
    args: &[Value],
) -> Option<(&'a BTreeMap<Key, BTreeSet<Key>>, usize)> {
    match filter {
        // An optional filter is "skip it if the argument is null", which a given argument turns into the comparison.
        Cond::Or { of } => match &of[..] {
            [Cond::ArgNull { arg }, compared] if args[*arg] != Value::Null => {
                index_condition(table, compared, args)
            }
            _ => None,
        },
        Cond::Cmp {
            col,
            op: Op::Eq,
            arg,
        } => table
            .indexes
            .get(&table.column(col)?)
            .map(|index| (index, *arg)),
        Cond::And { of } => of
            .iter()
            .find_map(|inner| index_condition(table, inner, args)),
        _ => None,
    }
}

/// `None` is SQL's "unknown", which keeps a row out like false does.
fn holds(
    table: &Table,
    filter: &Cond,
    row: &Packed,
    args: &[Value],
) -> Result<Option<bool>, Failure> {
    let column = |name: &str| {
        table
            .column(name)
            .map(|index| row.view(index))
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
        Cond::Null { col, negated } => {
            Some(matches!(column(col)?, View::Other(Value::Null)) != *negated)
        }
        Cond::Flag { col } => match column(col)? {
            View::Other(Value::Bool(value)) => Some(value),
            _ => None,
        },
        Cond::ArgNull { arg } => Some(args[*arg] == Value::Null),
    })
}

fn describe(column: &Column) -> String {
    format!(
        "{}{}",
        column.kind.name(),
        if column.nullable { " or null" } else { "" }
    )
}

fn create_all(models: &[Table]) -> Vec<Migration> {
    models
        .iter()
        .map(|table| Migration::CreateTable {
            name: table.name.clone(),
            key: table.columns[table.key].name.clone(),
            columns: table.columns.clone(),
        })
        .collect()
}

fn read(path: &str) -> Result<Vec<u8>, String> {
    match File::open(path) {
        Ok(mut file) => {
            let mut text = Vec::new();
            file.read_to_end(&mut text)
                .map_err(|error| format!("cannot read {path}: {error}"))?;
            Ok(text)
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Vec::new()),
        Err(error) => Err(format!("cannot open {path}: {error}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_packed_row_unpacks_to_what_it_was() {
        let row = vec![
            Value::Int(-1),
            Value::Int(i64::MAX),
            Value::Int(i64::MIN),
            Value::Null,
            Value::Bool(true),
            Value::Bool(false),
            Value::Float(-0.5),
            Value::Text("héllo".into()),
            Value::Text("".into()),
            Value::Date(-40),
            Value::DateTime(1_700_000_000_000_000),
            Value::Uuid([7; 16]),
            Value::Decimal("12.50".into()),
        ];
        let packed = Packed::new(&row);
        assert_eq!(packed.unpack(), row);
        for (column, value) in row.iter().enumerate() {
            assert_eq!(&packed.get(column), value);
        }
    }

    #[test]
    fn a_text_is_compared_without_being_copied() {
        let packed = Packed::new(&[Value::Int(1), Value::Text("python".into())]);
        let python = Value::Text("python".into());
        assert_eq!(packed.view(1).compare(&python), Some(Ordering::Equal));
        assert_eq!(packed.view(1).compare(&Value::Int(1)), None);
        assert_eq!(packed.view(0).compare(&Value::Int(2)), Some(Ordering::Less));
    }

    #[test]
    fn an_argument_of_another_kind_finds_no_row() {
        let column = |name: &str, kind| Column {
            name: name.into(),
            kind,
            nullable: false,
            default: None,
        };
        let mut table = Table::new(
            "t".into(),
            vec![column("id", Kind::Int), column("tag", Kind::Str)],
            0,
        );
        table.index(1);
        for id in 1..=5 {
            table.put(vec![Value::Int(id), Value::Text("a".into())]);
        }
        let cmp = |col: &str| Cond::Cmp {
            col: col.into(),
            op: Op::Eq,
            arg: 0,
        };
        for (col, wrong) in [
            ("id", Value::Text("a".into())),
            ("id", Value::Bool(true)),
            ("tag", Value::Int(5)),
            ("tag", Value::Float(5.0)),
        ] {
            let found = matching(&table, Some(&cmp(col)), &[wrong]).ok().unwrap();
            assert!(found.is_empty(), "{col}");
        }
        let found = matching(&table, Some(&cmp("tag")), &[Value::Text("a".into())])
            .ok()
            .unwrap();
        assert_eq!(found.len(), 5);
    }
}
