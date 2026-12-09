use std::cell::{Cell, RefCell};
use std::error::Error;
use std::pin::pin;
use std::time::Duration;

use futures_util::stream::FuturesUnordered;
use futures_util::{StreamExt, TryStreamExt};
use tokio::sync::{Semaphore, SemaphorePermit};
use tokio::task::JoinHandle;
use tokio::time::error::Elapsed;
use tokio::time::{Instant, sleep, timeout, timeout_at};
use tokio_postgres::error::{DbError, Severity};
use tokio_postgres::types::Type;
use tokio_postgres::{Client, Config, NoTls, Row, Statement};

use crate::compiler::Results;
use crate::inputs::{MAX_PARAMS, Scalars};
use crate::ir::Mode;
use crate::json;
use crate::response::Response;
use crate::scalar::{Kind, Literal, Scalar, is_supported};
use crate::worker::local_runtime;

const STARTUP_TIMEOUT: Duration = Duration::from_secs(5);
const ACCEPT_TIMEOUT: Duration = Duration::from_secs(1);
const RETRY_DELAY: Duration = Duration::from_millis(50);
/// How long to make do with fewer connections after Postgres refused one.
const EXTRA_RETRY_DELAY: Duration = Duration::from_secs(10);
const QUERY_TIMEOUT: Duration = Duration::from_secs(5);
/// Postgres enforces the query timeout, so this only passes when it stops answering.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(6);
const DEFAULT_POOL_SIZE: usize = 2;

pub struct Query {
    /// Position among the queries of all routes.
    pub id: usize,
    pub route: String,
    pub sql: String,
    pub mode: Mode,
    pub args: Vec<Argument>,
    /// What Postgres expects for each argument, filled in at startup.
    pub types: Vec<Type>,
}

pub enum Argument {
    Param(usize),
    Input(usize, Kind),
    Lit(Literal),
}

impl Argument {
    fn scalar<'a>(&'a self, scalars: &Scalars<'a>) -> Scalar<'a> {
        match self {
            Argument::Param(index) => scalars[*index],
            Argument::Input(index, _) => scalars[MAX_PARAMS + index],
            Argument::Lit(literal) => literal.scalar(),
        }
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
            .map_err(|error| format!("{}: {error} in {:?}", query.route, query.sql))?;
    }
    Ok(settings)
}

async fn check_query(connection: &Connection, query: &mut Query) -> Result<(), String> {
    let prepared = Prepared::new(connection, &query.sql).await?;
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
        match argument {
            Argument::Lit(literal) if !literal.scalar().converts_to(expected) => {
                let mut value = Vec::new();
                literal.scalar().write_json(&mut value);
                let value = String::from_utf8_lossy(&value);
                return Err(format!("{value} is not a valid {expected}"));
            }
            Argument::Input(_, kind) if !kind.fits(expected) => {
                let (number, kind) = (number + 1, kind.name());
                return Err(format!("${number} is {expected}, but the input is {kind}"));
            }
            _ => {}
        }
    }
    query.types = types.to_vec();
    Ok(())
}

/// The connections of one worker.
pub struct Pool {
    settings: Settings,
    query_count: usize,
    idle: RefCell<Vec<Connection>>,
    permits: Semaphore,
    /// When an extra connection may be opened again.
    extra_after: Cell<Instant>,
}

/// A connection that one request has to itself.
struct Lease<'a> {
    connection: Connection,
    _permit: SemaphorePermit<'a>,
}

impl Pool {
    pub fn new(settings: Settings, query_count: usize) -> Self {
        Pool {
            permits: Semaphore::new(settings.pool_size),
            idle: RefCell::default(),
            extra_after: Cell::new(Instant::now()),
            settings,
            query_count,
        }
    }

    /// Writes the JSON of each query to `results`, or returns the error response.
    pub async fn run(
        &self,
        queries: &[Query],
        scalars: &Scalars<'_>,
        results: &mut Results,
    ) -> Result<(), Response> {
        for query in queries {
            for (argument, expected) in query.args.iter().zip(&query.types) {
                if !argument.scalar(scalars).converts_to(expected) {
                    let is_input = matches!(argument, Argument::Input(..));
                    let status = if is_input { 422 } else { 400 };
                    return Err(Response::error_message(status, "Invalid parameter"));
                }
            }
        }

        let Some(mut leases) = self.lease(queries.len()).await else {
            return Err(Response::error(503));
        };
        let work = execute(&mut leases, queries, scalars, results);
        let Ok(succeeded) = work.await else {
            // The connections may still be busy, so they are not reused.
            log(&queries[0].route, "Postgres did not answer in time");
            return Err(Response::error(500));
        };
        for lease in leases {
            self.idle.borrow_mut().push(lease.connection);
        }
        if succeeded {
            Ok(())
        } else {
            Err(Response::error(500))
        }
    }

    /// Waits for one connection and adds free ones, up to `wanted`.
    async fn lease(&self, wanted: usize) -> Option<Vec<Lease<'_>>> {
        let deadline = Instant::now() + ACCEPT_TIMEOUT;
        let permit = timeout_at(deadline, self.permits.acquire())
            .await
            .ok()?
            .ok()?;
        let mut leases = Vec::with_capacity(wanted.min(self.settings.pool_size));
        leases.push(Lease {
            connection: self.connection(deadline).await?,
            _permit: permit,
        });
        // Waiting for a permit while holding a connection could deadlock.
        while leases.len() < wanted
            && let Ok(permit) = self.permits.try_acquire()
            && let Some(connection) = self.extra_connection(deadline).await
        {
            leases.push(Lease {
                connection,
                _permit: permit,
            });
        }
        Some(leases)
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

    async fn extra_connection(&self, deadline: Instant) -> Option<Connection> {
        if let Some(connection) = self.idle_connection() {
            return Some(connection);
        }
        if Instant::now() < self.extra_after.get() {
            return None;
        }
        let connection = self.open(deadline).await;
        if connection.is_err() {
            self.extra_after.set(Instant::now() + EXTRA_RETRY_DELAY);
        }
        connection.ok()
    }
}

/// Runs all queries at once, sharing the connections. Returns whether all succeeded,
/// or `Elapsed` when Postgres stopped answering.
async fn execute(
    leases: &mut [Lease<'_>],
    queries: &[Query],
    scalars: &Scalars<'_>,
    results: &mut Results,
) -> Result<bool, Elapsed> {
    let count = leases.len();
    for (index, query) in queries.iter().enumerate() {
        let prepare = leases[index % count].connection.prepare(query);
        if let Err(error) = timeout(ANSWER_TIMEOUT, prepare).await? {
            log(&query.route, &error);
            return Ok(false);
        }
    }

    let mut running = FuturesUnordered::new();
    for (index, (query, json)) in queries.iter().zip(results).enumerate() {
        let connection = &leases[index % count].connection;
        running.push(async move { (index, connection.run(query, scalars, json).await) });
    }

    // Queries can be waiting for each other, so the limit restarts after each one.
    let mut failed = Vec::new();
    while let Some((index, outcome)) = timeout(ANSWER_TIMEOUT, running.next()).await? {
        if let Err(error) = outcome {
            let connection = &leases[index % count].connection;
            log(&queries[index].route, &connection.failed(&error));
            failed.push(index);
        }
    }
    drop(running);

    for &index in &failed {
        // Preparing again recovers from a changed table.
        leases[index % count].connection.prepared[queries[index].id] = None;
    }
    Ok(failed.is_empty())
}

struct Connection {
    client: Client,
    task: JoinHandle<()>,
    /// Postgres reports a fatal error before it closes the socket.
    ended: Cell<bool>,
    /// By query id, prepared on first use.
    prepared: Vec<Option<Prepared>>,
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
            self.prepared[query.id] = Some(Prepared::new(self, &query.sql).await?);
        }
        Ok(())
    }

    async fn run(
        &self,
        query: &Query,
        scalars: &Scalars<'_>,
        json: &mut Vec<u8>,
    ) -> Result<(), tokio_postgres::Error> {
        let prepared = self.prepared[query.id].as_ref().expect("prepared before");
        let args = query.args.iter().map(|arg| arg.scalar(scalars));
        let mut rows = pin!(self.client.query_raw(&prepared.statement, args).await?);

        json.clear();
        if query.mode == Mode::All {
            json.push(b'[');
        }
        let mut count = 0;
        while let Some(row) = rows.try_next().await? {
            count += 1;
            match query.mode {
                Mode::One if count > 1 => continue,
                Mode::All if count > 1 => json.extend_from_slice(b", "),
                _ => {}
            }
            prepared.write_row(&row, json)?;
        }
        match query.mode {
            Mode::All => json.push(b']'),
            Mode::One if count == 0 => json.extend_from_slice(b"null"),
            Mode::One => {}
        }
        Ok(())
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        self.task.abort();
    }
}

struct Prepared {
    statement: Statement,
    /// The JSON before each value, like `{"id": ` and `, "name": `.
    keys: Vec<Vec<u8>>,
}

impl Prepared {
    async fn new(connection: &Connection, sql: &str) -> Result<Self, String> {
        let prepare = connection.client.prepare(sql).await;
        let statement = prepare.map_err(|error| connection.failed(&error))?;
        let mut keys = Vec::new();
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
                b", ".to_vec()
            };
            json::write_string(&mut key, name);
            key.extend_from_slice(b": ");
            keys.push(key);
        }
        Ok(Prepared { statement, keys })
    }

    fn write_row(&self, row: &Row, json: &mut Vec<u8>) -> Result<(), tokio_postgres::Error> {
        if self.keys.is_empty() {
            json.push(b'{');
        }
        for (index, key) in self.keys.iter().enumerate() {
            json.extend_from_slice(key);
            row.try_get::<_, Scalar>(index)?.write_json(json);
        }
        json.push(b'}');
        Ok(())
    }
}

fn describe(error: &tokio_postgres::Error) -> String {
    match error.source() {
        Some(source) if error.as_db_error().is_some() => source.to_string(),
        Some(source) => format!("{error}: {source}"),
        None => error.to_string(),
    }
}

/// Escaped, because an error can quote a request's values.
fn log(subject: &str, problem: &str) {
    eprintln!("{subject}: {}", problem.escape_debug());
}
