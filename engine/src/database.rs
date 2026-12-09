use std::cell::{Cell, RefCell};
use std::error::Error;
use std::rc::Rc;
use std::time::Duration;

use bumpalo::Bump;
use futures_util::stream::FuturesUnordered;
use futures_util::{StreamExt, TryStreamExt};
use tokio::sync::{Semaphore, SemaphorePermit};
use tokio::task::JoinHandle;
use tokio::time::error::Elapsed;
use tokio::time::{Instant, sleep, timeout, timeout_at};
use tokio_postgres::error::SqlState;
use tokio_postgres::error::{DbError, Severity};
use tokio_postgres::types::{Kind as PostgresKind, Type};
use tokio_postgres::{Client, Config, NoTls, Statement};

use crate::data::{Data, Kind, is_supported};
use crate::inputs::Scalars;
use crate::ir::{self, Dataclass, Mode};
use crate::json;
use crate::log;
use crate::response::Response;
use crate::worker::local_runtime;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(5);
const ACCEPT_TIMEOUT: Duration = Duration::from_secs(1);
const RETRY_DELAY: Duration = Duration::from_millis(50);
const QUERY_TIMEOUT: Duration = Duration::from_secs(5);
/// For all queries of a request, waiting for a connection included.
pub const HANDLER_TIMEOUT: Duration = Duration::from_secs(10);
/// Postgres enforces the query timeout, so this only passes when it stops answering.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(6);
const DEFAULT_POOL_SIZE: usize = 2;

pub struct Query {
    /// Position among the queries of all routes.
    pub id: usize,
    /// The route, or the file and line of the query.
    pub place: String,
    pub sql: String,
    pub mode: Mode,
    pub row: Row,
    pub args: Vec<Argument>,
    /// The answer when there is no row, or an empty list.
    pub missing: Option<Response>,
    /// What Postgres expects for each argument, filled in at startup.
    pub types: Vec<Type>,
}

/// What each row becomes.
pub enum Row {
    /// JSON with every column. Only in 0.4 handlers.
    Json,
    /// The only column.
    Scalar(Kind, bool),
    Object(&'static Dataclass),
}

impl Row {
    pub fn new(row: &ir::Type, types: &[Dataclass]) -> Result<Self, String> {
        if let Some((kind, nullable)) = row.scalar() {
            return Ok(Row::Scalar(kind, nullable));
        }
        let ir::Type::Dataclass(index) = row else {
            return Err("a row must be a dataclass, str, int or bool".to_string());
        };
        let dataclass = types
            .get(*index)
            .ok_or_else(|| format!("unknown type {index}"))?;
        for (name, kind) in &dataclass.fields {
            if kind.scalar().is_none() {
                let class = &dataclass.name;
                return Err(format!(
                    "{class}.{name}: a row can only have str, int and bool fields"
                ));
            }
        }
        Ok(Row::Object(Box::leak(Box::new(dataclass.clone()))))
    }

    /// The column name, kind and nullability of each value in a row.
    fn fields(&self) -> Vec<(&str, Kind, bool)> {
        match self {
            Row::Json => Vec::new(),
            Row::Scalar(kind, nullable) => vec![("", *kind, *nullable)],
            Row::Object(dataclass) => dataclass
                .fields
                .iter()
                .map(|(name, kind)| {
                    let (kind, nullable) = kind.scalar().expect("checked in `new`");
                    (name.as_str(), kind, nullable)
                })
                .collect(),
        }
    }

    /// How errors name a value.
    fn describe(&self, field: &str) -> String {
        match self {
            Row::Object(dataclass) => format!("{}.{field}", dataclass.name),
            _ => "the result".to_string(),
        }
    }
}

pub struct Argument {
    /// Only in 0.4 handlers. Other handlers compute their arguments.
    pub value: Option<ir::Argument>,
    pub kind: Kind,
}

impl Argument {
    pub fn data<'a>(&'a self, scalars: &Scalars<'a>) -> Data<'a> {
        match &self.value {
            Some(ir::Argument::Input(index)) => scalars[*index],
            Some(ir::Argument::Lit(literal)) => literal.scalar(),
            None => Data::Null,
        }
    }
}

/// The rows of one query.
pub struct Rows {
    rows: Vec<tokio_postgres::Row>,
    prepared: Rc<Prepared>,
}

impl Query {
    /// The JSON of a query in a 0.4 handler.
    pub fn write_json(&self, rows: &Rows, json: &mut Vec<u8>) -> Result<(), String> {
        let write_rows = |json: &mut Vec<u8>| -> Result<(), String> {
            for (index, row) in rows.rows.iter().enumerate() {
                if index > 0 {
                    json.push(b',');
                }
                rows.prepared.write_row(row, json)?;
            }
            Ok(())
        };
        match (self.mode, rows.rows.len()) {
            (Mode::Many, _) => {
                json.push(b'[');
                write_rows(json)?;
                json.push(b']');
            }
            (Mode::Maybe, 0) => json.extend_from_slice(b"null"),
            // A 0.4 handler may have written already, so it keeps the first row.
            (Mode::Maybe, _) => rows.prepared.write_row(&rows.rows[0], json)?,
        }
        Ok(())
    }

    /// The value of a typed query.
    pub fn read<'a>(&self, rows: &Rows, arena: &'a Bump) -> Result<Data<'a>, String> {
        match (self.mode, &rows.rows[..]) {
            (Mode::Maybe, []) => Ok(Data::Null),
            (Mode::Maybe, [row]) => self.read_row(row, &rows.prepared, arena),
            (Mode::Maybe, _) => Err("more than one row".to_string()),
            (Mode::Many, all) => {
                let mut values = bumpalo::collections::Vec::with_capacity_in(all.len(), arena);
                for row in all {
                    values.push(self.read_row(row, &rows.prepared, arena)?);
                }
                Ok(Data::List(values.into_bump_slice()))
            }
        }
    }

    fn read_row<'a>(
        &self,
        row: &tokio_postgres::Row,
        prepared: &Prepared,
        arena: &'a Bump,
    ) -> Result<Data<'a>, String> {
        let mut values = bumpalo::collections::Vec::with_capacity_in(prepared.columns.len(), arena);
        for ((field, _, nullable), &column) in self.row.fields().into_iter().zip(&prepared.columns)
        {
            // Text is copied, because the rows are gone before the handler ends.
            let value = match row.try_get(column).map_err(|error| describe(&error))? {
                Data::Text(text) => Data::Text(arena.alloc_str(text)),
                Data::Bool(value) => Data::Bool(value),
                Data::Int(value) => Data::Int(value),
                _ => Data::Null,
            };
            if value == Data::Null && !nullable {
                return Err(format!("{} is null", self.row.describe(field)));
            }
            values.push(value);
        }
        Ok(match self.row {
            Row::Object(dataclass) => Data::Object(dataclass, values.into_bump_slice()),
            _ => values[0],
        })
    }
}

#[derive(Clone)]
pub struct Settings {
    config: Config,
    pool_size: usize,
}

impl Settings {
    fn from_env() -> Result<Self, String> {
        let url = std::env::var("DATABASE_URL")
            .map_err(|_| "DATABASE_URL must be set to use the database".to_string())?;
        let config = url
            .parse()
            .map_err(|error| format!("DATABASE_URL: {}", describe(&error)))?;
        let pool_size = match std::env::var("DATABASE_POOL") {
            Ok(size) => size
                .parse()
                .ok()
                .filter(|size| (1..=Semaphore::MAX_PERMITS).contains(size))
                .ok_or_else(|| format!("DATABASE_POOL must be a positive number, not {size:?}"))?,
            Err(_) => DEFAULT_POOL_SIZE,
        };
        Ok(Settings { config, pool_size })
    }
}

/// Connects once to check every query and learn its argument types.
pub fn check(queries: &mut [Query]) -> Result<Settings, String> {
    let runtime = local_runtime().map_err(|error| error.to_string())?;
    runtime.block_on(check_all(queries))
}

async fn check_all(queries: &mut [Query]) -> Result<Settings, String> {
    let settings = Settings::from_env()?;
    let connect = Connection::open(&settings.config, queries.len());
    let connection = timeout(STARTUP_TIMEOUT, connect)
        .await
        .map_err(|_| "timed out".to_string())
        .and_then(|result| result.map_err(|error| describe(&error)))
        .map_err(|error| format!("cannot connect to the database: {error}"))?;

    for query in queries {
        check_query(&connection, query)
            .await
            .map_err(|error| match query.row {
                // Without a file and line, the SQL says which query it is.
                Row::Json => format!("{}: {error} in {:?}", query.place, query.sql),
                _ => format!("{}: {error}", query.place),
            })?;
    }
    Ok(settings)
}

async fn check_query(connection: &Connection, query: &mut Query) -> Result<(), String> {
    let prepared = Prepared::new(connection, query).await?;
    warn_about_nulls(connection, query, &prepared).await?;
    let types = prepared.statement.params();
    if types.len() != query.args.len() {
        return Err(format!(
            "expected {} arguments, got {}",
            types.len(),
            query.args.len()
        ));
    }
    for (number, (argument, expected)) in query.args.iter().zip(types).enumerate() {
        if !is_supported(expected) {
            return Err(format!("unsupported type {expected} for ${}", number + 1));
        }
        match &argument.value {
            Some(ir::Argument::Lit(literal)) if !literal.scalar().converts_to(expected) => {
                let mut value = Vec::new();
                literal.scalar().write_json(&mut value);
                let value = String::from_utf8_lossy(&value);
                return Err(format!("{value} is not a valid {expected}"));
            }
            Some(ir::Argument::Lit(_)) => {}
            _ if !argument.kind.fits(expected) => {
                let (number, kind) = (number + 1, argument.kind.name());
                return Err(format!("${number} is {expected}, but the value is {kind}"));
            }
            _ => {}
        }
    }
    query.types = types.to_vec();
    Ok(())
}

/// Postgres does not say whether a result can be null, but a plain column has `not null`.
async fn warn_about_nulls(
    connection: &Connection,
    query: &Query,
    prepared: &Prepared,
) -> Result<(), String> {
    let columns = prepared.statement.columns();
    for ((field, _, nullable), &index) in query.row.fields().into_iter().zip(&prepared.columns) {
        let column = &columns[index];
        let (false, Some(table), Some(number)) = (nullable, column.table_oid(), column.column_id())
        else {
            continue;
        };
        let sql = "SELECT attnotnull FROM pg_attribute WHERE attrelid = $1 AND attnum = $2";
        let row = connection.client.query_one(sql, &[&table, &number]).await;
        let is_not_null: bool = row
            .and_then(|row| row.try_get(0))
            .map_err(|error| describe(&error))?;
        if !is_not_null {
            let (name, column) = (query.row.describe(field), column.name());
            let problem =
                format!("warning: {name} is not optional, but column {column:?} can be null");
            log(&query.place, &problem);
        }
    }
    Ok(())
}

/// The connections of one worker.
pub struct Pool {
    settings: Settings,
    query_count: usize,
    idle: RefCell<Vec<Connection>>,
    permits: Semaphore,
}

impl Pool {
    pub fn new(settings: Settings, query_count: usize) -> Self {
        Pool {
            permits: Semaphore::new(settings.pool_size),
            idle: RefCell::default(),
            settings,
            query_count,
        }
    }

    pub async fn lease(&self) -> Result<Lease<'_>, Response> {
        let deadline = Instant::now() + ACCEPT_TIMEOUT;
        let permit = timeout_at(deadline, self.permits.acquire()).await;
        let permit = permit.ok().and_then(Result::ok);
        let lease = match permit {
            Some(permit) => self.connection(deadline).await.map(|connection| Lease {
                pool: self,
                connection: Some(connection),
                _permit: permit,
            }),
            None => None,
        };
        lease.ok_or_else(|| Response::error(503))
    }

    fn idle_connection(&self) -> Option<Connection> {
        let mut idle = self.idle.borrow_mut();
        while let Some(connection) = idle.pop() {
            if !connection.is_closed() {
                return Some(connection);
            }
        }
        None
    }

    async fn open(&self, deadline: Instant) -> Result<Connection, String> {
        let open = Connection::open(&self.settings.config, self.query_count);
        match timeout_at(deadline, open).await {
            Ok(result) => result.map_err(|error| describe(&error)),
            Err(_) => Err("timed out".to_string()),
        }
    }

    /// Keeps trying until the deadline, because another request may finish meanwhile.
    async fn connection(&self, deadline: Instant) -> Option<Connection> {
        loop {
            if let Some(connection) = self.idle_connection() {
                return Some(connection);
            }
            match self.open(deadline).await {
                Ok(connection) => return Some(connection),
                Err(problem) if Instant::now() + RETRY_DELAY >= deadline => {
                    log("cannot connect to the database", &problem);
                    return None;
                }
                Err(_) => sleep(RETRY_DELAY).await,
            }
        }
    }
}

/// The connection of one request.
pub struct Lease<'a> {
    pool: &'a Pool,
    /// `None` after Postgres stopped answering, or while a query runs.
    connection: Option<Connection>,
    _permit: SemaphorePermit<'a>,
}

impl Lease<'_> {
    /// Sends the queries together, each with its own `args` in order. The error of a
    /// query is its response, logged already. The error of all is for the whole group.
    pub async fn run(
        &mut self,
        queries: &[Query],
        args: &[Data<'_>],
        deadline: Instant,
    ) -> Result<Vec<Result<Rows, Response>>, Response> {
        let mut rest = args;
        let args: Vec<_> = queries
            .iter()
            .map(|query| {
                let (own, others) = rest.split_at(query.args.len());
                rest = others;
                own
            })
            .collect();
        let is_valid: Vec<bool> = queries
            .iter()
            .zip(&args)
            .map(|(query, args)| {
                let mut args = args.iter().zip(&query.types);
                args.all(|(argument, expected)| argument.converts_to(expected))
            })
            .collect();

        // Taken while the queries run, so that it is dropped if the request is.
        let mut connection = self.connection.take().ok_or_else(|| Response::error(500))?;
        let work = execute(&mut connection, queries, &args, &is_valid);
        match timeout_at(deadline, work).await {
            Ok(Ok(rows)) => {
                self.connection = Some(connection);
                let outcomes = rows
                    .into_iter()
                    .zip(is_valid)
                    .map(|(rows, is_valid)| match rows {
                        Some(rows) => Ok(rows),
                        None if !is_valid => Err(Response::error_message(422, "Invalid parameter")),
                        None => Err(Response::error(500)),
                    });
                Ok(outcomes.collect())
            }
            _ => {
                log(&queries[0].place, "Postgres did not answer in time");
                Err(Response::error(500))
            }
        }
    }
}

impl Drop for Lease<'_> {
    fn drop(&mut self) {
        if let Some(connection) = self.connection.take() {
            self.pool.idle.borrow_mut().push(connection);
        }
    }
}

/// Sends the valid queries before waiting, or returns `Elapsed` when Postgres stopped
/// answering. `None` is a query that was not sent or failed.
async fn execute(
    connection: &mut Connection,
    queries: &[Query],
    args: &[&[Data<'_>]],
    is_valid: &[bool],
) -> Result<Vec<Option<Rows>>, Elapsed> {
    let mut rows: Vec<_> = queries.iter().map(|_| None).collect();
    let mut is_prepared = Vec::new();
    for (query, &is_valid) in queries.iter().zip(is_valid) {
        let mut is_ready = is_valid;
        if is_valid && let Err(error) = timeout(ANSWER_TIMEOUT, connection.prepare(query)).await? {
            log(&query.place, &error);
            is_ready = false;
        }
        is_prepared.push(is_ready);
    }

    let shared = &*connection;
    let mut running = FuturesUnordered::new();
    for (index, (query, args)) in queries.iter().zip(args).enumerate() {
        if is_prepared[index] {
            running.push(async move { (index, shared.run(query, args).await) });
        }
    }

    // Queries wait for the ones before them, so the limit restarts after each one.
    let mut stale = Vec::new();
    while let Some((index, outcome)) = timeout(ANSWER_TIMEOUT, running.next()).await? {
        match outcome {
            Ok(result) => rows[index] = Some(result),
            Err(error) if is_stale(&error) => stale.push(index),
            Err(error) => log(&queries[index].place, &shared.failed(&error)),
        }
    }
    drop(running);

    // A migration changed a table, so the query is checked and run once more.
    for index in stale {
        let query = &queries[index];
        connection.prepared[query.id] = None;
        let retry = async {
            connection.prepare(query).await?;
            let result = connection.run(query, args[index]).await;
            result.map_err(|error| connection.failed(&error))
        };
        match timeout(ANSWER_TIMEOUT, retry).await? {
            Ok(result) => rows[index] = Some(result),
            Err(problem) => log(&query.place, &problem),
        }
    }
    Ok(rows)
}

fn is_stale(error: &tokio_postgres::Error) -> bool {
    error.as_db_error().is_some_and(|error| {
        *error.code() == SqlState::FEATURE_NOT_SUPPORTED
            && error
                .message()
                .starts_with("cached plan must not change result type")
    })
}

struct Connection {
    client: Client,
    task: JoinHandle<()>,
    /// Postgres reports a fatal error before it closes the socket.
    ended: Cell<bool>,
    /// By query id, prepared on first use.
    prepared: Vec<Option<Rc<Prepared>>>,
}

impl Connection {
    async fn open(config: &Config, query_count: usize) -> Result<Self, tokio_postgres::Error> {
        let (client, connection) = config.connect(NoTls).await?;
        let connection = Connection {
            client,
            task: tokio::task::spawn_local(async move {
                let _ = connection.await;
            }),
            ended: Cell::new(false),
            prepared: (0..query_count).map(|_| None).collect(),
        };
        let setup = format!("SET statement_timeout = {}", QUERY_TIMEOUT.as_millis());
        connection.client.batch_execute(&setup).await?;
        Ok(connection)
    }

    fn is_closed(&self) -> bool {
        self.ended.get() || self.client.is_closed()
    }

    /// Describes the error, noting whether it ends the connection.
    fn failed(&self, error: &tokio_postgres::Error) -> String {
        let severity = error.as_db_error().and_then(DbError::parsed_severity);
        if matches!(severity, Some(Severity::Fatal | Severity::Panic)) {
            self.ended.set(true);
        }
        describe(error)
    }

    async fn prepare(&mut self, query: &Query) -> Result<(), String> {
        if self.prepared[query.id].is_none() {
            self.prepared[query.id] = Some(Rc::new(Prepared::new(self, query).await?));
        }
        Ok(())
    }

    async fn run(&self, query: &Query, args: &[Data<'_>]) -> Result<Rows, tokio_postgres::Error> {
        let prepared = Rc::clone(self.prepared[query.id].as_ref().expect("prepared before"));
        let args = args.iter().copied();
        let rows = self.client.query_raw(&prepared.statement, args).await?;
        let rows = rows.try_collect().await?;
        Ok(Rows { rows, prepared })
    }

    /// Declares the type of each argument that Postgres cannot infer.
    async fn prepare_statement(&self, query: &Query) -> Result<Statement, String> {
        let unspecified = Type::new(String::new(), 0, PostgresKind::Simple, String::new());
        let mut declared = Vec::new();
        loop {
            let error = match self.client.prepare_typed(&query.sql, &declared).await {
                Ok(statement) => return Ok(statement),
                Err(error) => error,
            };
            let number = error
                .as_db_error()
                .filter(|error| *error.code() == SqlState::INDETERMINATE_DATATYPE)
                .and_then(|error| error.message().rsplit_once('$')?.1.parse::<usize>().ok())
                .filter(|&number| {
                    declared
                        .get(number - 1)
                        .is_none_or(|kind: &Type| kind.oid() == 0)
                });
            let Some((number, argument)) =
                number.and_then(|number| Some((number, query.args.get(number - 1)?)))
            else {
                return Err(self.failed(&error));
            };
            if declared.len() < number {
                declared.resize(number, unspecified.clone());
            }
            declared[number - 1] = argument.kind.postgres();
        }
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        self.task.abort();
    }
}

struct Prepared {
    statement: Statement,
    /// The JSON before each value, like `{"id":` and `,"name":`. Only in 0.4 handlers.
    keys: Vec<Vec<u8>>,
    /// The column of each field.
    columns: Vec<usize>,
}

impl Prepared {
    async fn new(connection: &Connection, query: &Query) -> Result<Self, String> {
        let statement = connection.prepare_statement(query).await?;
        let mut keys = Vec::new();
        if !matches!(query.row, Row::Json) {
            let columns = find_columns(&statement, query)?;
            return Ok(Prepared {
                statement,
                keys,
                columns,
            });
        }
        for (index, column) in statement.columns().iter().enumerate() {
            let name = column.name();
            if !is_supported(column.type_()) {
                return Err(format!(
                    "unsupported type {} for column {name:?}",
                    column.type_()
                ));
            }
            if statement.columns()[..index]
                .iter()
                .any(|earlier| earlier.name() == name)
            {
                return Err(format!("duplicate column {name:?}"));
            }
            let mut key = if index == 0 {
                b"{".to_vec()
            } else {
                b",".to_vec()
            };
            json::write_string(&mut key, name);
            key.push(b':');
            keys.push(key);
        }
        Ok(Prepared {
            statement,
            keys,
            columns: Vec::new(),
        })
    }

    fn write_row(&self, row: &tokio_postgres::Row, json: &mut Vec<u8>) -> Result<(), String> {
        if self.keys.is_empty() {
            json.push(b'{');
        }
        for (index, key) in self.keys.iter().enumerate() {
            json.extend_from_slice(key);
            let value = row
                .try_get::<_, Data>(index)
                .map_err(|error| describe(&error))?;
            value.write_json(json);
        }
        json.push(b'}');
        Ok(())
    }
}

/// The column of each field, checked against its type.
fn find_columns(statement: &Statement, query: &Query) -> Result<Vec<usize>, String> {
    let columns = statement.columns();
    let is_scalar = matches!(query.row, Row::Scalar(..));
    if is_scalar && columns.len() != 1 {
        return Err(format!("expected one column, got {}", columns.len()));
    }
    let mut found = Vec::new();
    for (field, kind, _) in query.row.fields() {
        let name = query.row.describe(field);
        let mut matching =
            (0..columns.len()).filter(|&index| is_scalar || columns[index].name() == field);
        let index = matching
            .next()
            .ok_or_else(|| format!("{name} has no column"))?;
        if matching.next().is_some() {
            return Err(format!("{name} has more than one column"));
        }
        let column = &columns[index];
        if !kind.reads(column.type_()) {
            let (kind, column_name, column_type) = (kind.name(), column.name(), column.type_());
            return Err(format!(
                "{name} is {kind}, but column {column_name:?} is {column_type}"
            ));
        }
        found.push(index);
    }
    Ok(found)
}

fn describe(error: &tokio_postgres::Error) -> String {
    match error.source() {
        Some(source) if error.as_db_error().is_some() => source.to_string(),
        Some(source) => format!("{error}: {source}"),
        None => error.to_string(),
    }
}
