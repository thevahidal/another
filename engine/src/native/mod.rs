mod plan;
mod store;

pub use plan::Plan;

use std::sync::Arc;

use bumpalo::Bump;
use tokio::sync::{OwnedRwLockWriteGuard, RwLock};
use tokio::time::Instant;

use crate::compiler::Arguments;
use crate::data::{Data, Kind};
use crate::database::{Query, Row};
use crate::ir::{Mode, TableDef};
use crate::response::Response;
use plan::{Cond, Count, Op};
pub use store::{Column, Migration, Store};
use store::{Failure, Syncer, Table, Transaction, Value};

/// The most rows a handler may read at once, like Postgres.
const MAX_ROWS: usize = 10_000;

#[derive(Clone)]
pub struct Settings {
    store: Arc<RwLock<Store>>,
    sync: Option<Arc<Syncer>>,
}

pub struct Rows {
    rows: Vec<Vec<Value>>,
    changed: u64,
}

/// Opens the store, creating the tables of the models, and checks every plan against them.
pub fn check(queries: &mut [Query], path: &str, schema: &[TableDef]) -> Result<Settings, String> {
    let tables = schema.iter().map(table).collect::<Result<Vec<_>, _>>()?;
    let path = (path != ":memory:").then_some(path);
    let mut store = Store::open(path, tables)?;
    for query in queries.iter() {
        check_query(&store, query).map_err(|error| format!("{}: {error}", query.place))?;
        if let Some(plan) = &query.plan {
            for (table, column) in equalities(plan) {
                store.index(&table, &column);
            }
        }
    }
    Ok(Settings {
        sync: store.syncer(),
        store: Arc::new(RwLock::new(store)),
    })
}

/// The columns that a plan looks rows up by, which are worth an index.
fn equalities(plan: &Plan) -> Vec<(String, String)> {
    fn columns(filter: &Cond, found: &mut Vec<String>) {
        match filter {
            Cond::Cmp {
                col, op: Op::Eq, ..
            } => found.push(col.clone()),
            Cond::And { of } => of.iter().for_each(|inner| columns(inner, found)),
            Cond::Or { of } => {
                if let [Cond::ArgNull { .. }, compared] = &of[..] {
                    columns(compared, found);
                }
            }
            _ => {}
        }
    }
    let (table, filter) = match plan {
        Plan::Select { table, filter, .. }
        | Plan::Count { table, filter }
        | Plan::Update { table, filter, .. }
        | Plan::Delete { table, filter } => (table, filter),
        Plan::Insert { .. } => return Vec::new(),
    };
    let mut found = Vec::new();
    if let Some(filter) = filter {
        columns(filter, &mut found);
    }
    found.into_iter().map(|c| (table.clone(), c)).collect()
}

fn table(def: &TableDef) -> Result<Table, String> {
    let name = &def.name;
    let mut columns = Vec::new();
    for column in &def.columns {
        let (kind, nullable) = column
            .kind
            .scalar()
            .ok_or_else(|| format!("{name}.{}: a column holds one value", column.name))?;
        columns.push(Column {
            name: column.name.clone(),
            kind,
            nullable,
            default: column
                .default
                .as_ref()
                .and_then(|value| literal(kind, value)),
        });
    }
    let key = def
        .key
        .as_ref()
        .and_then(|key| columns.iter().position(|column| &column.name == key))
        .ok_or_else(|| format!("{name} has no key column: set `key=` on the class"))?;
    if columns[key].kind == Kind::Decimal {
        return Err(format!(
            "{name}: a decimal cannot be the key of the native database yet"
        ));
    }
    Ok(Table::new(name.clone(), columns, key))
}

/// A default from the models, as a value of the column's kind.
fn literal(kind: Kind, value: &serde_json::Value) -> Option<Value> {
    match (kind, value) {
        (Kind::Str, serde_json::Value::String(text)) => Some(Value::Text(text.as_str().into())),
        (Kind::Int, serde_json::Value::Number(number)) => number.as_i64().map(Value::Int),
        (Kind::Float, serde_json::Value::Number(number)) => number.as_f64().map(Value::Float),
        (Kind::Bool, serde_json::Value::Bool(value)) => Some(Value::Bool(*value)),
        _ => None,
    }
}

fn column_of<'t>(table: &'t Table, name: &str) -> Result<&'t Column, String> {
    table
        .column(name)
        .map(|index| &table.columns[index])
        .ok_or_else(|| format!("{} has no column {name:?}", table.name))
}

fn argument(args: &[Kind], index: usize) -> Result<Kind, String> {
    args.get(index)
        .copied()
        .ok_or_else(|| format!("the plan uses argument {index}, which does not exist"))
}

/// A float column also takes an int, like Postgres.
fn same(column: &Column, kind: Kind) -> Result<(), String> {
    if column.kind == kind || (column.kind == Kind::Float && kind == Kind::Int) {
        return Ok(());
    }
    let (wanted, got) = (column.kind.name(), kind.name());
    Err(format!(
        "{} is {wanted}, but the value is {got}",
        column.name
    ))
}

fn check_condition(filter: &Cond, table: &Table, args: &[Kind]) -> Result<(), String> {
    match filter {
        Cond::And { of } | Cond::Or { of } => of
            .iter()
            .try_for_each(|inner| check_condition(inner, table, args)),
        Cond::Not { of } => check_condition(of, table, args),
        Cond::Cmp { col, arg, .. } => {
            let column = column_of(table, col)?;
            if column.kind == Kind::Decimal {
                return Err(format!(
                    "{col} is a decimal, which the native database cannot compare yet"
                ));
            }
            same(column, argument(args, *arg)?)
        }
        Cond::Null { col, .. } | Cond::Flag { col } => column_of(table, col).map(|_| ()),
        Cond::ArgNull { arg } => argument(args, *arg).map(|_| ()),
    }
}

fn check_shape(query: &Query, table: &Table, columns: &[String]) -> Result<(), String> {
    let fields = query.row.fields();
    if fields.len() != columns.len() {
        return Err("the row and the columns do not match".to_string());
    }
    for (column, (field, kind, nullable)) in columns.iter().zip(fields) {
        let column = column_of(table, column)?;
        if column.kind != kind {
            let (have, wanted) = (column.kind.name(), kind.name());
            return Err(format!(
                "{field}: the column is {have}, but the field is {wanted}"
            ));
        }
        if column.nullable && !nullable {
            return Err(format!(
                "{field}: the column can be null, so write `| None`"
            ));
        }
    }
    Ok(())
}

fn check_query(store: &Store, query: &Query) -> Result<(), String> {
    let plan = query.plan.as_ref().ok_or(
        "the native database runs calls on a Model, not SQL: use Model methods, or Postgres",
    )?;
    let args = &query.args[..];
    let find = |name: &str| {
        store
            .table(name)
            .ok_or_else(|| format!("no table {name:?}"))
    };
    let optional = |filter: &Option<Cond>, table: &Table| match filter {
        Some(filter) => check_condition(filter, table, args),
        None => Ok(()),
    };

    match plan {
        Plan::Select {
            table,
            columns,
            filter,
            limit,
            offset,
            order,
        } => {
            let table = find(table)?;
            optional(filter, table)?;
            for item in order {
                if column_of(table, &item.col)?.kind == Kind::Decimal {
                    return Err(format!(
                        "{} is a decimal, which the native database cannot sort by yet",
                        item.col
                    ));
                }
            }
            for count in [limit, offset].into_iter().flatten() {
                if let Count::Arg { arg } = count {
                    argument(args, *arg)?;
                }
            }
            check_shape(query, table, columns)
        }
        Plan::Count { table, filter } => optional(filter, find(table)?),
        Plan::Insert {
            table,
            set,
            returning,
        } => {
            let table = find(table)?;
            for (column, index) in set {
                same(column_of(table, column)?, argument(args, *index)?)?;
            }
            check_shape(query, table, returning)
        }
        Plan::Update { table, set, filter } => {
            let table = find(table)?;
            for (column, index) in set {
                if table.column(column) == Some(table.key) {
                    return Err(format!(
                        "{column} is the key, which an update cannot change"
                    ));
                }
                same(column_of(table, column)?, argument(args, *index)?)?;
            }
            optional(filter, table)
        }
        Plan::Delete { table, filter } => optional(filter, find(table)?),
    }
}

pub struct Pool {
    settings: Settings,
}

impl Pool {
    pub fn new(settings: Settings) -> Self {
        Pool { settings }
    }

    pub async fn lease(&self) -> Result<Lease, Response> {
        Ok(Lease {
            store: self.settings.store.clone(),
            sync: self.settings.sync.clone(),
            writes: false,
            guard: None,
            transaction: Transaction::default(),
        })
    }
}

/// The work of one handler. A handler that writes holds the store alone until it ends.
pub struct Lease {
    store: Arc<RwLock<Store>>,
    sync: Option<Arc<Syncer>>,
    writes: bool,
    guard: Option<OwnedRwLockWriteGuard<Store>>,
    transaction: Transaction,
}

impl Lease {
    pub fn begin(&mut self, writes: bool) {
        self.writes |= writes;
    }

    pub async fn run(
        &mut self,
        queries: &[Query],
        arguments: &Arguments<'_>,
        _deadline: Instant,
    ) -> Result<Vec<Result<crate::backend::Rows, Response>>, Response> {
        let mut values = &arguments.values[..];
        let mut answers = Vec::with_capacity(queries.len());
        if self.writes && self.guard.is_none() {
            self.guard = Some(self.store.clone().write_owned().await);
        }
        let reader = match self.guard {
            Some(_) => None,
            None => Some(self.store.read().await),
        };
        for query in queries {
            if query.is_batch {
                return Err(Response::error(500));
            }
            let (own, others) = values.split_at(query.args.len());
            values = others;
            let args: Vec<Value> = own
                .iter()
                .zip(&query.args)
                .map(|(data, kind)| to_value(data, *kind))
                .collect();
            let plan = query.plan.as_ref().expect("checked at startup");
            let outcome = match (&mut self.guard, &reader) {
                (Some(guard), _) => guard.run(&mut self.transaction, plan, &args),
                (None, Some(reader)) => reader.read(plan, &args).map(|rows| (rows, 0)),
                (None, None) => unreachable!("one of them is taken"),
            };
            answers.push(match outcome {
                Ok((rows, changed)) if rows.len() > MAX_ROWS => {
                    crate::log(&query.place, "more than 10000 rows");
                    let _ = changed;
                    Err(Response::error(500))
                }
                Ok((rows, changed)) => Ok(crate::backend::Rows::Native(Rows { rows, changed })),
                Err(failure) => Err(answer(&query.place, failure)),
            });
        }
        Ok(answers)
    }

    pub async fn end(
        &mut self,
        commit: bool,
        place: &str,
        _deadline: Instant,
    ) -> Result<(), Response> {
        let transaction = std::mem::take(&mut self.transaction);
        let Some(mut guard) = self.guard.take() else {
            return Ok(());
        };
        self.writes = false;
        if !commit {
            guard.rollback(transaction);
            return Ok(());
        }
        // Rolled back if the log cannot take it. The wait for the disk is after the lock is let go, so that
        // other writers can add theirs and share the flush.
        let line = match guard.commit(transaction) {
            Ok(line) => line,
            Err(problem) => {
                crate::log(place, &problem);
                return Err(Response::error(500));
            }
        };
        drop(guard);
        if let (Some(sync), true) = (&self.sync, line > 0)
            && let Err(problem) = sync.durable(line).await
        {
            crate::log(place, &problem);
            return Err(Response::error(500));
        }
        Ok(())
    }
}

impl Drop for Lease {
    fn drop(&mut self) {
        // A request that stopped halfway leaves nothing behind.
        if let Some(mut guard) = self.guard.take() {
            guard.rollback(std::mem::take(&mut self.transaction));
        }
    }
}

fn answer(place: &str, failure: Failure) -> Response {
    match failure {
        Failure::Conflict => Response::error(409),
        Failure::Invalid => Response::error_message(422, "Invalid input"),
        Failure::Internal(problem) => {
            crate::log(place, &problem);
            Response::error(500)
        }
    }
}

fn to_value(data: &Data, kind: Kind) -> Value {
    match *data {
        Data::Null => Value::Null,
        Data::Bool(value) => Value::Bool(value),
        Data::Int(value) if kind == Kind::Float => Value::Float(value as f64),
        Data::Int(value) => Value::Int(value),
        Data::Float(value) => Value::Float(value),
        Data::Date(days) => Value::Date(days),
        Data::DateTime(micros) => Value::DateTime(micros),
        Data::Uuid(bytes) => Value::Uuid(bytes),
        Data::Decimal(text) => Value::Decimal((*text).into()),
        Data::Text(text) => Value::Text((*text).into()),
        Data::List(_) | Data::Object(..) => Value::Null,
    }
}

fn to_data<'a>(value: &Value, arena: &'a Bump) -> Data<'a> {
    match value {
        Value::Null => Data::Null,
        Value::Bool(value) => Data::Bool(*value),
        Value::Int(value) => Data::Int(*value),
        Value::Float(value) => Data::Float(*value),
        Value::Text(text) => Data::Text(arena.alloc_str(text)),
        Value::Date(days) => Data::Date(*days),
        Value::DateTime(micros) => Data::DateTime(*micros),
        Value::Uuid(bytes) => Data::Uuid(*bytes),
        Value::Decimal(text) => Data::Decimal(arena.alloc_str(text)),
    }
}

/// The value of a query, from what the store answered.
pub fn read<'a>(query: &Query, rows: &Rows, arena: &'a Bump) -> Result<Data<'a>, String> {
    match (query.mode, &rows.rows[..]) {
        (Mode::Maybe, []) => Ok(Data::Null),
        (Mode::Maybe, [row]) => read_row(query, row, arena),
        (Mode::Maybe, _) => Err("more than one row".to_string()),
        (Mode::Execute, _) => Ok(Data::Int(rows.changed as i64)),
        (Mode::Many, all) => {
            let mut values = bumpalo::collections::Vec::with_capacity_in(all.len(), arena);
            for row in all {
                values.push(read_row(query, row, arena)?);
            }
            Ok(Data::List(values.into_bump_slice()))
        }
    }
}

fn read_row<'a>(query: &Query, row: &[Value], arena: &'a Bump) -> Result<Data<'a>, String> {
    let mut values = bumpalo::collections::Vec::with_capacity_in(row.len(), arena);
    for ((field, _, nullable), value) in query.row.fields().into_iter().zip(row) {
        let value = to_data(value, arena);
        if value == Data::Null && !nullable {
            return Err(format!("{} is null", query.row.describe(field)));
        }
        values.push(value);
    }
    Ok(match query.row {
        Row::Object(dataclass) => Data::Object(dataclass, values.into_bump_slice()),
        _ => values[0],
    })
}
