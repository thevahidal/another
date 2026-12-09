use bumpalo::Bump;
use tokio::time::Instant;

use crate::app::App;
use crate::compiler::{FETCH, MAX_QUERIES, Results};
use crate::data::Data;
use crate::database::{HANDLER_TIMEOUT, Lease, Pool};
use crate::http::{self, Request};
use crate::inputs;
use crate::log;
use crate::response::Response;
use crate::router::Match;

/// Larger buffers are given back after a request.
const MAX_KEPT: usize = 64 * 1024;

/// What a request needs while it is handled. The client's next request reuses it.
#[derive(Default)]
pub struct Frame {
    path: String,
    query: Vec<u8>,
    /// The decoded text of the inputs.
    text: String,
    scratch: Vec<u8>,
    results: Results,
    /// What the handler computes.
    arena: Bump,
    /// The response body, unless the response has its own.
    pub body: Vec<u8>,
}

impl Frame {
    /// Keeps what is needed from the request and finds its route.
    pub fn start(&mut self, app: &App, request: &Request) -> Match {
        http::unquote(request.path, false, &mut self.scratch, &mut self.path);
        self.query.extend_from_slice(request.query);
        app.router.find(request.method, &self.path)
    }

    /// Checks the inputs, runs the queries and then the handler.
    /// `json` is the request body, or `None` when it counts as `{}`.
    pub async fn respond<'a>(
        &mut self,
        app: &'a App,
        found: Match,
        json: Option<&[u8]>,
        database: Option<&Pool>,
    ) -> Result<&'a Response, Response> {
        let index = match found {
            Match::Route(index) => index,
            Match::NotFound => return Ok(&app.not_found),
            Match::MethodNotAllowed => return Ok(&app.method_not_allowed),
        };
        let mut params = [""; _];
        app.router.capture(index, &self.path, &mut params);

        let mut scalars = [Data::Null; _];
        let route = &app.routes[index];
        inputs::read(
            &route.inputs,
            &params,
            &self.query,
            json,
            &mut self.scratch,
            &mut self.text,
            &mut scalars,
        )?;
        let queries = &app.queries[route.queries.clone()];
        let deadline = Instant::now() + HANDLER_TIMEOUT;
        let mut lease = None;
        let mut fetched = [None; MAX_QUERIES];
        let locals = self.arena.alloc_slice_fill_copy(route.locals, &Data::Null);
        let mut arguments = Vec::new();

        let legacy = &queries[route.legacy.clone()];
        if !legacy.is_empty() {
            arguments.extend(
                legacy
                    .iter()
                    .flat_map(|query| &query.args)
                    .map(|arg| arg.data(&scalars)),
            );
            let lease = lease.insert(lease_from(database).await?);
            let rows = lease.run(legacy, &arguments, deadline).await?;
            arguments.clear();
            for ((query, rows), json) in legacy.iter().zip(rows).zip(&mut self.results) {
                if let Err(problem) = query.write_json(&rows?, json) {
                    log(&query.place, &problem);
                    return Err(Response::error(500));
                }
            }
        }

        let mut resume = 0;
        let response = loop {
            let code = (route.handler)(
                &scalars,
                &self.results,
                &mut self.body,
                &self.arena,
                &fetched,
                locals.as_mut_ptr(),
                &mut arguments,
                resume,
            );
            let Some(number) = code.checked_sub(FETCH) else {
                break code;
            };
            let group = &route.groups[number as usize];
            let lease = match &mut lease {
                Some(lease) => lease,
                None => lease.insert(lease_from(database).await?),
            };
            let rows = lease
                .run(&queries[group.clone()], &arguments, deadline)
                .await?;
            arguments.clear();
            // In source order, so that the first query that cannot go on decides.
            for (index, rows) in group.clone().zip(rows) {
                let query = &queries[index];
                let value = query.read(&rows?, &self.arena).map_err(|problem| {
                    log(&query.place, &problem);
                    Response::error(500)
                })?;
                if let Some(missing) = &query.missing
                    && matches!(value, Data::Null | Data::List([]))
                {
                    return Ok(missing);
                }
                fetched[index] = Some(value);
            }
            resume = number as usize + 1;
        };
        let response = &app.responses[response as usize];
        if let Some(problem) = &response.problem {
            log(&route.name, problem);
        }
        Ok(response)
    }

    /// Must be called before the next request.
    pub fn clear(&mut self) {
        self.arena.reset();
        let buffers = [&mut self.query, &mut self.body];
        for buffer in self.results.iter_mut().chain(buffers) {
            buffer.clear();
            buffer.shrink_to(MAX_KEPT);
        }
        for text in [&mut self.path, &mut self.text] {
            text.clear();
            text.shrink_to(MAX_KEPT);
        }
    }
}

async fn lease_from(database: Option<&Pool>) -> Result<Lease<'_>, Response> {
    match database {
        Some(database) => database.lease().await,
        None => Err(Response::error(500)),
    }
}
