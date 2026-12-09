//! Reading and changing the tables of a database, for `python -m another db`.

use std::collections::BTreeMap;

use serde_json::json;
use tokio::runtime::Builder;
use tokio_postgres::{Client, NoTls};

use crate::native::{Migration, Store};

/// The tables as `{"tables": {name: {"key": column, "columns": [{"name", "type", "nullable"}]}}}`.
pub fn read(database: &str) -> Result<String, String> {
    match database.strip_prefix("native:") {
        Some(":memory:") => Ok(json!({ "tables": {} }).to_string()),
        Some(path) => Store::peek(path).map(|store| store.schema().to_string()),
        None => postgres(
            database,
            |client| async move { postgres_schema(&client).await },
        ),
    }
}

/// Makes the changes in one transaction. For Postgres they are SQL statements, for the native database `Migration`s.
pub fn change(database: &str, changes: &str) -> Result<(), String> {
    match database.strip_prefix("native:") {
        Some(path) => {
            let changes: Vec<Migration> = serde_json::from_str(changes)
                .map_err(|error| format!("invalid changes: {error}"))?;
            Store::open(Some(path), Vec::new())?.migrate(changes)
        }
        None => {
            let statements: Vec<String> = serde_json::from_str(changes)
                .map_err(|error| format!("invalid changes: {error}"))?;
            let script = format!("BEGIN;\n{};\nCOMMIT;", statements.join(";\n"));
            postgres(database, |client| async move {
                client
                    .batch_execute(&script)
                    .await
                    .map_err(|error| crate::database::describe_error(&error))
            })
        }
    }
}

fn postgres<T, F, Fut>(url: &str, work: F) -> Result<T, String>
where
    F: FnOnce(Client) -> Fut,
    Fut: Future<Output = Result<T, String>>,
{
    let config: tokio_postgres::Config = url
        .parse()
        .map_err(|error| format!("database url: {}", crate::database::describe_error(&error)))?;
    let runtime = Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|error| error.to_string())?;
    runtime.block_on(async {
        let (client, connection) = config.connect(NoTls).await.map_err(|error| {
            format!(
                "cannot connect to the database: {}",
                crate::database::describe_error(&error)
            )
        })?;
        let task = tokio::spawn(connection);
        let result = work(client).await;
        task.abort();
        result
    })
}

async fn postgres_schema(client: &Client) -> Result<String, String> {
    let rows = client
        .query(
            "select c.relname, a.attname, t.typname, not a.attnotnull, \
                    coalesce(i.indisprimary, false) \
             from pg_class c \
             join pg_namespace n on n.oid = c.relnamespace \
             join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped \
             join pg_type t on t.oid = a.atttypid \
             left join pg_index i on i.indrelid = c.oid and i.indisprimary and a.attnum = any(i.indkey) \
             where c.relkind = 'r' and n.nspname = current_schema() \
             order by c.relname, a.attnum",
            &[],
        )
        .await
        .map_err(|error| crate::database::describe_error(&error))?;
    let mut tables: BTreeMap<String, (Option<String>, Vec<serde_json::Value>)> = BTreeMap::new();
    for row in rows {
        let (table, column, kind): (String, String, String) = (row.get(0), row.get(1), row.get(2));
        let (nullable, primary): (bool, bool) = (row.get(3), row.get(4));
        let entry = tables.entry(table).or_default();
        if primary {
            entry.0 = Some(column.clone());
        }
        entry
            .1
            .push(json!({ "name": column, "type": kind_of(&kind), "nullable": nullable }));
    }
    let tables: serde_json::Map<String, serde_json::Value> = tables
        .into_iter()
        .map(|(name, (key, columns))| (name, json!({ "key": key, "columns": columns })))
        .collect();
    Ok(json!({ "tables": tables }).to_string())
}

/// The kind of a Postgres type, or its own name when the models cannot say it.
fn kind_of(type_name: &str) -> String {
    match type_name {
        "text" | "varchar" | "bpchar" => "str",
        "int2" | "int4" | "int8" => "int",
        "bool" => "bool",
        "float4" | "float8" => "float",
        "numeric" => "decimal",
        "date" => "date",
        "timestamptz" => "datetime",
        "uuid" => "uuid",
        other => other,
    }
    .to_string()
}
