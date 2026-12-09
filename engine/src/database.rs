use std::cell::{Cell, RefCell};
use std::error::Error;
use std::rc::Rc;
use std::time::Duration;

use bumpalo::Bump;
use futures_util::future::join;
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

use crate::compiler::{Arguments, MAX_ITEMS};
use crate::data::{Data, Kind, Numeric, is_supported};
use crate::ir::{self, Dataclass, Mode};
use crate::log;
use crate::response::Response;
use crate::worker::local_runtime;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(5);
const ACCEPT_TIMEOUT: Duration = Duration::from_secs(1);
const RETRY_DELAY: Duration = Duration::from_millis(50);
const QUERY_TIMEOUT: Duration = Duration::from_secs(5);
const TOO_MANY: &str = "At most 10000 items";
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
    pub args: Vec<Kind>,
    /// The answer when there is no row, or an empty list.
    pub missing: Option<Response>,
    /// An `execute` that runs once for each item of a list.
    pub is_batch: bool,
    /// What Postgres expects for each argument, filled in at startup.
    pub types: Vec<Type>,
    /// What the native database runs, instead of `sql`.
    pub plan: Option<crate::native::Plan>,
}

/// What each row becomes.
pub enum Row {
    /// No columns are read.
    Count,
    /// The only column.
    Scalar(Kind, bool),
    Object(&'static Dataclass),
}

impl Row {
    pub fn for_fetch(fetch: &ir::Fetch, method: &str, types: &[Dataclass]) -> Result<Self, String> {
        match (fetch.mode, &fetch.row) {
            (Mode::Execute, _) if matches!(method, "GET" | "HEAD") => {
                Err("execute in a GET handler".to_string())
            }
            (Mode::Execute, None) => Ok(Row::Count),
            (Mode::Execute, Some(_)) => Err("execute has no row".to_string()),
            (_, Some(row)) => Row::new(row, types),
            (_, None) => Err("missing row".to_string()),
        }
    }

    fn new(row: &ir::Type, types: &[Dataclass]) -> Result<Self, String> {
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
    pub(crate) fn fields(&self) -> Vec<(&str, Kind, bool)> {
        match self {
            Row::Count => Vec::new(),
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
    pub(crate) fn describe(&self, field: &str) -> String {
        match self {
            Row::Object(dataclass) => format!("{}.{field}", dataclass.name),
            _ => "the result".to_string(),
        }
    }
}

/// The rows of one query.
pub struct Rows {
    rows: Vec<tokio_postgres::Row>,
    prepared: Rc<Prepared>,
    /// For `execute`.
    changed: u64,
}

impl Query {
    /// The value of a typed query.
    pub fn read<'a>(&self, rows: &Rows, arena: &'a Bump) -> Result<Data<'a>, String> {
        match (self.mode, &rows.rows[..]) {
            (Mode::Maybe, []) => Ok(Data::Null),
            (Mode::Maybe, [row]) => self.read_row(row, &rows.prepared, arena),
            (Mode::Maybe, _) => Err("more than one row".to_string()),
            (Mode::Execute, _) => Ok(Data::Int(rows.changed as i64)),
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
            let value = if *row.columns()[column].type_() == Type::NUMERIC {
                let value = row.try_get::<_, Option<Numeric>>(column);
                match value.map_err(|error| describe_error(&error))? {
                    Some(Numeric(text)) => Data::Decimal(arena.alloc_str(&text)),
                    None => Data::Null,
                }
            } else {
                match row
                    .try_get(column)
                    .map_err(|error| describe_error(&error))?
                {
                    Data::Text(text) => Data::Text(arena.alloc_str(text)),
                    Data::Null => Data::Null,
                    Data::Bool(value) => Data::Bool(value),
                    Data::Int(value) => Data::Int(value),
                    Data::Float(value) => Data::Float(value),
                    Data::Date(days) => Data::Date(days),
                    Data::DateTime(micros) => Data::DateTime(micros),
                    Data::Uuid(bytes) => Data::Uuid(bytes),
                    Data::Decimal(_) | Data::List(_) | Data::Object(..) => {
                        unreachable!("not read from Postgres as Data")
                    }
                }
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
    /// One connection keeps a transaction open until it closes, which rolls it back.
    rollback: bool,
}

impl Settings {
    fn new(url: Option<&str>, pool: Option<usize>, rollback: bool) -> Result<Self, String> {
        let url = url.ok_or_else(|| {
            "this app has queries but no database: pass database=Postgres(url) to Another()"
                .to_string()
        })?;
        let config = url
            .parse()
            .map_err(|error| format!("database url: {}", describe_error(&error)))?;
        let pool_size = match pool {
            _ if rollback => 1,
            Some(size) if (1..=Semaphore::MAX_PERMITS).contains(&size) => size,
            Some(size) => return Err(format!("the pool must be a positive number, not {size}")),
            None => DEFAULT_POOL_SIZE,
        };
        Ok(Settings {
            config,
            pool_size,
            rollback,
        })
    }
}

/// Connects once to check every query and learn its argument types.
pub fn check(
    queries: &mut [Query],
    url: Option<&str>,
    pool: Option<usize>,
    rollback: bool,
) -> Result<Settings, String> {
    let settings = Settings::new(url, pool, rollback)?;
    let runtime = local_runtime().map_err(|error| error.to_string())?;
    runtime.block_on(check_all(queries, settings))
}

async fn check_all(queries: &mut [Query], settings: Settings) -> Result<Settings, String> {
    let connect = Connection::open(&settings.config, queries.len(), false);
    let connection = timeout(STARTUP_TIMEOUT, connect)
        .await
        .map_err(|_| "timed out".to_string())
        .and_then(|result| result.map_err(|error| describe_error(&error)))
        .map_err(|error| format!("cannot connect to the database: {error}"))?;

    for query in queries {
        check_query(&connection, query)
            .await
            .map_err(|error| format!("{}: {error}", query.place))?;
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
            let hint = hint(expected);
            return Err(format!(
                "unsupported type {expected} for ${}{hint}",
                number + 1
            ));
        }
        if !argument.fits(expected) {
            let (number, kind) = (number + 1, argument.name());
            return Err(format!("${number} is {expected}, but the value is {kind}"));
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
            .map_err(|error| describe_error(&error))?;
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
                state: Transaction::None,
                statements: &WRITE,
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
        let settings = &self.settings;
        let open = Connection::open(&settings.config, self.query_count, settings.rollback);
        match timeout_at(deadline, open).await {
            Ok(result) => result.map_err(|error| describe_error(&error)),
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
    state: Transaction,
    statements: &'static Statements,
}

/// What starts and ends the transaction of a handler.
struct Statements {
    begin: &'static str,
    commit: &'static str,
    rollback: &'static str,
}

const WRITE: Statements = Statements {
    begin: "BEGIN READ WRITE",
    commit: "COMMIT",
    rollback: "ROLLBACK",
};

/// In rollback mode, a handler's transaction is a savepoint in the one that stays open.
const SAVEPOINT_WRITE: Statements = Statements {
    begin: "SAVEPOINT handler",
    // Nothing is committed, so deferred constraints are checked here instead, in a
    // savepoint of their own so that they stay deferred for the next handler.
    commit: "SAVEPOINT constraints; SET CONSTRAINTS ALL IMMEDIATE; \
        ROLLBACK TO SAVEPOINT constraints; RELEASE SAVEPOINT handler",
    rollback: "ROLLBACK TO SAVEPOINT handler; RELEASE SAVEPOINT handler",
};

/// A failed read would end the open transaction without its own savepoint.
const SAVEPOINT_READ: Statements = Statements {
    begin: "SAVEPOINT handler; SET TRANSACTION READ ONLY",
    commit: "RELEASE SAVEPOINT handler",
    rollback: SAVEPOINT_WRITE.rollback,
};

#[derive(Clone, Copy, PartialEq)]
enum Transaction {
    None,
    /// `BEGIN` goes with the next queries.
    Starting,
    Started,
    /// The handler must run again from the start, after a rollback.
    Stale,
}

impl Lease<'_> {
    /// Makes the queries from now on one transaction, until `end`. A handler that
    /// reads only needs one in rollback mode.
    pub fn begin(&mut self, writes: bool) {
        if self.state != Transaction::None {
            return;
        }
        self.statements = match (self.pool.settings.rollback, writes) {
            (false, false) => return,
            (false, true) => &WRITE,
            (true, false) => &SAVEPOINT_READ,
            (true, true) => &SAVEPOINT_WRITE,
        };
        self.state = Transaction::Starting;
    }

    pub fn is_stale(&self) -> bool {
        self.state == Transaction::Stale
    }

    /// Sends the queries together, each with its own `args` in order. The error of a
    /// query is its response, logged already. The error of all is for the whole group.
    pub async fn run(
        &mut self,
        queries: &[Query],
        arguments: &Arguments<'_>,
        deadline: Instant,
    ) -> Result<Vec<Result<Rows, Response>>, Response> {
        let mut values = &arguments.values[..];
        let mut items = arguments.items.iter();
        // The arguments of each time a query runs, or `None` for too many items.
        let args: Vec<Option<Vec<&[Data]>>> = queries
            .iter()
            .map(|query| {
                let count = match query.is_batch {
                    true => *items.next().expect("each batch has a count"),
                    false => 1,
                };
                if count > MAX_ITEMS {
                    return None;
                }
                let (own, others) = values.split_at(query.args.len() * count);
                values = others;
                Some(
                    (0..count)
                        .map(|row| &own[row * query.args.len()..][..query.args.len()])
                        .collect(),
                )
            })
            .collect();

        // Taken while the queries run, so that it is dropped if the request is.
        let mut connection = self.connection.take().ok_or_else(|| Response::error(500))?;
        let begin = (self.state == Transaction::Starting).then_some(self.statements.begin);
        if begin.is_some() {
            self.state = Transaction::Started;
        }
        let work = execute(&mut connection, queries, &args, begin, self.state);
        match timeout_at(deadline, work).await {
            Ok(Ok((outcomes, is_stale))) => {
                self.connection = Some(connection);
                if is_stale {
                    self.state = Transaction::Stale;
                }
                Ok(outcomes)
            }
            _ => {
                log(&queries[0].place, "Postgres did not answer in time");
                Err(Response::error(500))
            }
        }
    }

    /// Commits or rolls back the transaction, if there is one. A failed commit
    /// is the response instead.
    pub async fn end(
        &mut self,
        commit: bool,
        place: &str,
        deadline: Instant,
    ) -> Result<(), Response> {
        if self.state == Transaction::None {
            return Ok(());
        }
        // Postgres would answer a commit of a failed transaction with a rollback.
        let commit = commit && self.state != Transaction::Stale;
        let statements = self.statements;
        let connection = self.connection.take().ok_or_else(|| Response::error(500))?;
        let end = async {
            if !commit {
                return connection.client.batch_execute(statements.rollback).await;
            }
            let committed = connection.client.batch_execute(statements.commit).await;
            // Only a savepoint is left open by a failed commit.
            if committed.is_err() {
                connection.client.batch_execute(statements.rollback).await?;
            }
            committed
        };
        // Without an answer, nobody knows if it was saved, so the connection is closed.
        let Ok(ended) = timeout_at(deadline, end).await else {
            log(place, "Postgres did not answer in time");
            return Err(Response::error(500));
        };
        let outcome = ended.map_err(|error| failure(place, &connection, &error));
        if !connection.is_closed() {
            self.connection = Some(connection);
            self.state = Transaction::None;
        }
        if commit { outcome } else { Ok(()) }
    }
}

impl Drop for Lease<'_> {
    fn drop(&mut self) {
        // A connection in a transaction is closed, which rolls it back.
        if let Some(connection) = self.connection.take()
            && self.state == Transaction::None
        {
            self.pool.idle.borrow_mut().push(connection);
        }
    }
}

/// Sends the valid queries before waiting, or returns `Elapsed` when Postgres stopped
/// answering. Also says whether a changed table needs the handler to run again.
async fn execute(
    connection: &mut Connection,
    queries: &[Query],
    args: &[Option<Vec<&[Data<'_>]>>],
    begin: Option<&str>,
    state: Transaction,
) -> Result<(Vec<Result<Rows, Response>>, bool), Elapsed> {
    let mut outcomes = Vec::new();
    let mut is_ready = Vec::new();
    let shared = &*connection;
    // Only queries that were never run before wait for this.
    let prepare = async {
        let mut prepared = Vec::new();
        for (query, args) in queries.iter().zip(args) {
            let Some(args) = args else {
                prepared.push((Err(Response::error_message(422, TOO_MANY)), Ok(())));
                continue;
            };
            let is_valid = args.iter().all(|args| {
                let mut args = args.iter().zip(&query.types);
                args.all(|(argument, expected)| argument.converts_to(expected))
            });
            let invalid = Response::error_message(422, "Invalid parameter");
            let valid = if is_valid { Ok(()) } else { Err(invalid) };
            prepared.push((valid, shared.prepare(query).await));
        }
        prepared
    };
    let prepared = timeout(ANSWER_TIMEOUT, prepare).await?;
    for (query, (valid, prepared)) in queries.iter().zip(prepared) {
        outcomes.push(match (valid, prepared) {
            (Err(response), _) => Err(response),
            (_, Err(problem)) => {
                log(&query.place, &problem);
                Err(Response::error(500))
            }
            (Ok(()), Ok(())) => {
                is_ready.push(outcomes.len());
                Ok(Rows {
                    rows: Vec::new(),
                    prepared: shared.prepared.borrow()[query.id]
                        .clone()
                        .expect("just prepared"),
                    changed: 0,
                })
            }
        });
    }

    // `BEGIN` goes in the same round trip as the queries. Should it fail, they run
    // outside a transaction, where connections are read-only, and the handler is a 500.
    let begin = async {
        let began = shared.client.batch_execute(begin?).await;
        began.map_err(|error| shared.failed(&error)).err()
    };
    let running = FuturesUnordered::new();
    for &index in &is_ready {
        let query = &queries[index];
        for (row, args) in args[index].iter().flatten().enumerate() {
            running.push(async move { (index, row, shared.run(query, args).await) });
        }
    }
    // `join` polls `begin` first, so it is sent first.
    let (began, finished) = join(begin, collect(running)).await;
    let finished = finished?;
    if let Some(problem) = began {
        log(&queries[0].place, &problem);
        let failed = queries.iter().map(|_| Err(Response::error(500))).collect();
        return Ok((failed, false));
    }

    let mut stale = Vec::new();
    // The earliest row that failed, which decides when a batch fails.
    let mut failed_at = vec![usize::MAX; queries.len()];
    for (index, row, outcome) in finished {
        match (outcome, &mut outcomes[index]) {
            (Ok(rows), Ok(total)) => {
                total.changed += rows.changed;
                total.rows = rows.rows;
            }
            (Ok(_), Err(_)) => {}
            (Err(error), outcome) if is_stale(&error) => {
                stale.push(index);
                *outcome = Err(Response::error(500));
            }
            (Err(error), outcome) => {
                let response = failure(&queries[index].place, shared, &error);
                if row < failed_at[index] {
                    failed_at[index] = row;
                    *outcome = Err(response);
                }
            }
        }
    }

    // A migration changed a table, so the query is checked again.
    for &index in &stale {
        connection.prepared.borrow_mut()[queries[index].id] = None;
    }
    // A transaction has failed, so the whole handler runs again. Otherwise only the query.
    if state != Transaction::None {
        return Ok((outcomes, !stale.is_empty()));
    }
    for index in stale {
        let query = &queries[index];
        let retry = async {
            if let Err(problem) = connection.prepare(query).await {
                log(&query.place, &problem);
                return Err(Response::error(500));
            }
            let args = args[index]
                .as_ref()
                .expect("only batches can have too many");
            let result = connection.run(query, args[0]).await;
            result.map_err(|error| failure(&query.place, connection, &error))
        };
        outcomes[index] = timeout(ANSWER_TIMEOUT, retry).await?;
    }
    Ok((outcomes, false))
}

/// Waits for every query. Queries wait for the ones before them, so the limit restarts
/// after each answer.
async fn collect<T>(
    mut running: FuturesUnordered<impl Future<Output = T>>,
) -> Result<Vec<T>, Elapsed> {
    let mut finished = Vec::with_capacity(running.len());
    while let Some(outcome) = timeout(ANSWER_TIMEOUT, running.next()).await? {
        finished.push(outcome);
    }
    Ok(finished)
}

/// The response for a failed query. Only an unexpected failure is logged.
fn failure(place: &str, connection: &Connection, error: &tokio_postgres::Error) -> Response {
    let code = error.code().cloned();
    match code {
        Some(
            SqlState::UNIQUE_VIOLATION
            | SqlState::FOREIGN_KEY_VIOLATION
            | SqlState::EXCLUSION_VIOLATION,
        ) => Response::error(409),
        Some(
            SqlState::NOT_NULL_VIOLATION
            | SqlState::CHECK_VIOLATION
            | SqlState::STRING_DATA_RIGHT_TRUNCATION,
        ) => Response::error_message(422, "Invalid input"),
        // An earlier query of the transaction failed, and that one decides.
        Some(SqlState::IN_FAILED_SQL_TRANSACTION) => Response::error(500),
        _ => {
            log(place, &connection.failed(error));
            Response::error(500)
        }
    }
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
    prepared: RefCell<Vec<Option<Rc<Prepared>>>>,
}

impl Connection {
    async fn open(
        config: &Config,
        query_count: usize,
        rollback: bool,
    ) -> Result<Self, tokio_postgres::Error> {
        let (client, connection) = config.connect(NoTls).await?;
        let connection = Connection {
            client,
            task: tokio::task::spawn_local(async move {
                let _ = connection.await;
            }),
            ended: Cell::new(false),
            prepared: RefCell::new(vec![None; query_count]),
        };
        // Handlers that write start a transaction that allows it.
        let mut setup = format!(
            "SET statement_timeout = {}; SET default_transaction_read_only = on",
            QUERY_TIMEOUT.as_millis()
        );
        if rollback {
            setup += "; BEGIN READ WRITE";
        }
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
        describe_error(error)
    }

    async fn prepare(&self, query: &Query) -> Result<(), String> {
        if self.prepared.borrow()[query.id].is_none() {
            let prepared = Rc::new(Prepared::new(self, query).await?);
            self.prepared.borrow_mut()[query.id] = Some(prepared);
        }
        Ok(())
    }

    async fn run(&self, query: &Query, args: &[Data<'_>]) -> Result<Rows, tokio_postgres::Error> {
        let prepared = self.prepared.borrow()[query.id]
            .clone()
            .expect("prepared before");
        let args = args.iter().copied();
        let statement = &prepared.statement;
        let (rows, changed) = match query.mode {
            Mode::Execute => (Vec::new(), self.client.execute_raw(statement, args).await?),
            _ => (
                self.client
                    .query_raw(statement, args)
                    .await?
                    .try_collect()
                    .await?,
                0,
            ),
        };
        Ok(Rows {
            rows,
            prepared,
            changed,
        })
    }

    /// Declares the type of each argument that Postgres cannot infer.
    async fn prepare_statement(&self, query: &Query) -> Result<Statement, String> {
        let unspecified = Type::new(String::new(), 0, PostgresKind::Simple, String::new());
        // After startup these are known, so no prepare fails inside a transaction.
        let mut declared = query.types.clone();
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
            declared[number - 1] = argument.postgres();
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
    /// The column of each field.
    columns: Vec<usize>,
}

impl Prepared {
    async fn new(connection: &Connection, query: &Query) -> Result<Self, String> {
        let statement = connection.prepare_statement(query).await?;
        let columns = find_columns(&statement, query)?;
        Ok(Prepared { statement, columns })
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
            let hint = hint(column_type);
            return Err(format!(
                "{name} is {kind}, but column {column_name:?} is {column_type}{hint}"
            ));
        }
        found.push(index);
    }
    Ok(found)
}

/// A `timestamp` has no time zone, so Python could not tell which moment it is.
fn hint(kind: &Type) -> &'static str {
    if *kind == Type::TIMESTAMP {
        "; use timestamptz, which knows the time zone"
    } else {
        ""
    }
}

pub(crate) fn describe_error(error: &tokio_postgres::Error) -> String {
    match error.source() {
        Some(source) if error.as_db_error().is_some() => source.to_string(),
        Some(source) => format!("{error}: {source}"),
        None => error.to_string(),
    }
}
