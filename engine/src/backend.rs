//! The database an app runs on, chosen by the settings it is loaded with.

use bumpalo::Bump;
use tokio::time::Instant;

use crate::compiler::Arguments;
use crate::data::Data;
use crate::database::{self, Query};
use crate::ir::TableDef;
use crate::native;
use crate::response::Response;

#[derive(Clone)]
pub enum Settings {
    Postgres(Box<database::Settings>),
    Native(native::Settings),
}

/// `native:path` is the native database, in a file, or in memory for `native::memory:`. A url is Postgres.
pub fn check(
    queries: &mut [Query],
    url: Option<&str>,
    pool: Option<usize>,
    rollback: bool,
    schema: &[TableDef],
) -> Result<Settings, String> {
    match url.and_then(|url| url.strip_prefix("native:")) {
        Some(path) => native::check(queries, path, schema).map(Settings::Native),
        None => database::check(queries, url, pool, rollback)
            .map(|settings| Settings::Postgres(Box::new(settings))),
    }
}

pub enum Pool {
    Postgres(Box<database::Pool>),
    Native(native::Pool),
}

impl Pool {
    pub fn new(settings: Settings, query_count: usize) -> Self {
        match settings {
            Settings::Postgres(settings) => {
                Pool::Postgres(Box::new(database::Pool::new(*settings, query_count)))
            }
            Settings::Native(settings) => Pool::Native(native::Pool::new(settings)),
        }
    }

    pub async fn lease(&self) -> Result<Lease<'_>, Response> {
        match self {
            Pool::Postgres(pool) => pool.lease().await.map(Lease::Postgres),
            Pool::Native(pool) => pool.lease().await.map(Lease::Native),
        }
    }
}

pub enum Lease<'a> {
    Postgres(database::Lease<'a>),
    Native(native::Lease),
}

pub enum Rows {
    Postgres(database::Rows),
    Native(native::Rows),
}

impl Lease<'_> {
    pub fn begin(&mut self, writes: bool) {
        match self {
            Lease::Postgres(lease) => lease.begin(writes),
            Lease::Native(lease) => lease.begin(writes),
        }
    }

    pub fn is_stale(&self) -> bool {
        match self {
            Lease::Postgres(lease) => lease.is_stale(),
            Lease::Native(_) => false,
        }
    }

    pub async fn run(
        &mut self,
        queries: &[Query],
        arguments: &Arguments<'_>,
        deadline: Instant,
    ) -> Result<Vec<Result<Rows, Response>>, Response> {
        match self {
            Lease::Postgres(lease) => {
                let answers = lease.run(queries, arguments, deadline).await?;
                Ok(answers
                    .into_iter()
                    .map(|rows| rows.map(Rows::Postgres))
                    .collect())
            }
            Lease::Native(lease) => lease.run(queries, arguments, deadline).await,
        }
    }

    pub async fn end(
        &mut self,
        commit: bool,
        place: &str,
        deadline: Instant,
    ) -> Result<(), Response> {
        match self {
            Lease::Postgres(lease) => lease.end(commit, place, deadline).await,
            Lease::Native(lease) => lease.end(commit, place, deadline).await,
        }
    }
}

pub fn read<'a>(query: &Query, rows: &Rows, arena: &'a Bump) -> Result<Data<'a>, String> {
    match rows {
        Rows::Postgres(rows) => query.read(rows, arena),
        Rows::Native(rows) => native::read(query, rows, arena),
    }
}
