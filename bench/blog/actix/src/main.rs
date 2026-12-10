use std::collections::HashMap;
use std::env;

use actix_web::http::StatusCode;
use actix_web::{App, HttpRequest, HttpResponse, HttpServer, web};
use deadpool_postgres::{Manager, ManagerConfig, Pool, RecyclingMethod};
use serde::Serialize;
use serde_json::Value;

#[derive(Serialize)]
struct Post {
    id: i64,
    author_name: String,
    title: String,
    tag: String,
    body: String,
}

#[derive(Serialize)]
struct Comment {
    id: i64,
    post_id: i64,
    author: String,
    text: String,
}

#[derive(Serialize)]
struct Page {
    post: Post,
    comments: Vec<Comment>,
}

const POST: &str = "select id, author_name, title, tag, body from posts";
const COMMENTS: &str = "select id, post_id, author, text from comments where post_id = $1 order by id limit 20";

fn error(status: u16, message: &str) -> HttpResponse {
    HttpResponse::build(StatusCode::from_u16(status).unwrap())
        .json(serde_json::json!({ "detail": message }))
}

fn invalid() -> HttpResponse {
    error(422, "Invalid input")
}

fn post(row: &tokio_postgres::Row) -> Post {
    Post {
        id: row.get(0),
        author_name: row.get(1),
        title: row.get(2),
        tag: row.get(3),
        body: row.get(4),
    }
}

fn comment(row: &tokio_postgres::Row) -> Comment {
    Comment {
        id: row.get(0),
        post_id: row.get(1),
        author: row.get(2),
        text: row.get(3),
    }
}

async fn posts(pool: web::Data<Pool>, query: web::Query<HashMap<String, String>>) -> HttpResponse {
    let limit = match query.get("limit").map_or(Ok(20), |text| text.parse::<i64>()) {
        Ok(limit) if (1..=50).contains(&limit) => limit,
        _ => return invalid(),
    };
    let offset = match query.get("offset").map_or(Ok(0), |text| text.parse::<i64>()) {
        Ok(offset) if offset >= 0 => offset,
        _ => return invalid(),
    };
    let tag = query.get("tag").cloned();
    let Ok(client) = pool.get().await else {
        return error(500, "no connection");
    };
    let sql = format!("{POST} where ($1::text is null or tag = $1) order by id desc limit $2 offset $3");
    let Ok(statement) = client.prepare_cached(&sql).await else {
        return error(500, "query failed");
    };
    match client.query(&statement, &[&tag, &limit, &offset]).await {
        Ok(rows) => HttpResponse::Ok().json(rows.iter().map(post).collect::<Vec<_>>()),
        Err(_) => error(500, "query failed"),
    }
}

async fn page(pool: web::Data<Pool>, id: web::Path<String>) -> HttpResponse {
    let Ok(id) = id.parse::<i64>() else {
        return invalid();
    };
    let Ok(client) = pool.get().await else {
        return error(500, "no connection");
    };
    let sql = format!("{POST} where id = $1");
    let (Ok(one), Ok(many)) = futures_util::future::join(client.prepare_cached(&sql), client.prepare_cached(COMMENTS)).await else {
        return error(500, "query failed");
    };
    // Both go out on one connection together, which tokio-postgres pipelines.
    let (found, comments) = futures_util::future::join(client.query_opt(&one, &[&id]), client.query(&many, &[&id])).await;
    match (found, comments) {
        (Ok(Some(row)), Ok(rows)) => HttpResponse::Ok().json(Page {
            post: post(&row),
            comments: rows.iter().map(comment).collect(),
        }),
        (Ok(None), _) => error(404, "Post not found"),
        _ => error(500, "query failed"),
    }
}

async fn add_comment(pool: web::Data<Pool>, request: HttpRequest, body: web::Bytes) -> HttpResponse {
    match request.headers().get("authorization").and_then(|value| value.to_str().ok()) {
        None => return error(401, "Bearer token required"),
        Some("Bearer bench-token") => {}
        Some(_) => return error(401, "Bad token"),
    }
    let Ok(Value::Object(body)) = serde_json::from_slice::<Value>(&body) else {
        return error(400, "Bad JSON");
    };
    let (Some(post_id), Some(author), Some(text)) = (
        body.get("post_id").and_then(Value::as_i64),
        body.get("author").and_then(Value::as_str),
        body.get("text").and_then(Value::as_str),
    ) else {
        return invalid();
    };
    if !(1..=500).contains(&text.chars().count()) {
        return invalid();
    }
    let Ok(client) = pool.get().await else {
        return error(500, "no connection");
    };
    let (Ok(exists), Ok(insert)) = futures_util::future::join(
        client.prepare_cached("select 1 from posts where id = $1"),
        client.prepare_cached("insert into comments (post_id, author, text) values ($1, $2, $3) returning id, post_id, author, text"),
    )
    .await
    else {
        return error(500, "query failed");
    };
    match client.query_opt(&exists, &[&post_id]).await {
        Ok(Some(_)) => {}
        Ok(None) => return error(404, "Post not found"),
        Err(_) => return error(500, "query failed"),
    }
    match client.query_one(&insert, &[&post_id, &author, &text]).await {
        Ok(row) => HttpResponse::Created().json(comment(&row)),
        Err(_) => error(500, "query failed"),
    }
}

#[actix_web::main]
async fn main() -> std::io::Result<()> {
    let url = env::var("BLOG_DATABASE").expect("BLOG_DATABASE");
    let size = env::var("BLOG_POOL").ok().and_then(|text| text.parse().ok()).unwrap_or(2);
    let workers = env::var("BLOG_WORKERS").ok().and_then(|text| text.parse().ok()).unwrap_or(1);
    let config = url.parse::<tokio_postgres::Config>().expect("a database url");
    let manager = Manager::from_config(
        config,
        tokio_postgres::NoTls,
        ManagerConfig { recycling_method: RecyclingMethod::Fast },
    );
    let pool = Pool::builder(manager).max_size(size).build().expect("a pool");
    let pool = web::Data::new(pool);
    HttpServer::new(move || {
        App::new()
            .app_data(pool.clone())
            .route("/posts", web::get().to(posts))
            .route("/posts/{id}", web::get().to(page))
            .route("/comments", web::post().to(add_comment))
    })
    .workers(workers)
    .bind(("0.0.0.0", 8000))?
    .run()
    .await
}
