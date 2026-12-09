use bumpalo::Bump;
use tokio::time::Instant;

use crate::app::App;
use crate::app::Route;
use crate::backend::{self, Lease, Pool};
use crate::compiler::{FETCH, MAX_QUERIES};
use crate::data::Data;
use crate::database::HANDLER_TIMEOUT;
use crate::http::{self, Request};
use crate::inputs;
use crate::inputs::Scalars;
use crate::ir::Mode;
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
    headers: Vec<u8>,
    /// The decoded text of the inputs.
    text: String,
    scratch: Vec<u8>,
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
        let found = app.router.find(request.method, &self.path);
        if app.route(found).is_some_and(|route| route.reads_headers) {
            self.headers.extend_from_slice(request.headers);
        }
        found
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
            &self.headers,
            json,
            &mut self.scratch,
            &mut self.text,
            &self.arena,
            &mut scalars,
        )?;
        let mut session = Session {
            pool: database,
            lease: None,
            deadline: Instant::now() + HANDLER_TIMEOUT,
        };
        let (body, arena) = (&mut self.body, &self.arena);
        let mut outcome = run(app, route, &scalars, body, arena, &mut session).await;
        // A table changed under the transaction, so it runs once more from the start.
        if let Some(stale) = session.lease.as_mut().filter(|lease| lease.is_stale()) {
            stale.end(false, &route.name, session.deadline).await?;
            body.clear();
            outcome = run(app, route, &scalars, body, arena, &mut session).await;
            if session.lease.as_ref().is_some_and(Lease::is_stale) {
                log(&route.name, "tables changed again during the request");
                outcome = Err(Response::error(500));
            }
        }
        if let Some(lease) = &mut session.lease {
            let commit = matches!(outcome, Ok(response) if response.status < 400);
            lease.end(commit, &route.name, session.deadline).await?;
        }
        let response = outcome?;
        if let Some(problem) = &response.problem {
            log(&route.name, problem);
        }
        Ok(response)
    }

    /// Must be called before the next request.
    pub fn clear(&mut self) {
        self.arena.reset();
        for buffer in [&mut self.query, &mut self.headers, &mut self.body] {
            buffer.clear();
            buffer.shrink_to(MAX_KEPT);
        }
        for text in [&mut self.path, &mut self.text] {
            text.clear();
            text.shrink_to(MAX_KEPT);
        }
    }
}

/// The database work of one request.
struct Session<'p> {
    pool: Option<&'p Pool>,
    /// Taken at the first query.
    lease: Option<Lease<'p>>,
    deadline: Instant,
}

/// Runs the handler and the queries it waits for.
async fn run<'a>(
    app: &'a App,
    route: &Route,
    scalars: &Scalars<'_>,
    body: &mut Vec<u8>,
    arena: &Bump,
    session: &mut Session<'_>,
) -> Result<&'a Response, Response> {
    let queries = &app.queries[route.queries.clone()];
    let mut fetched = [None; MAX_QUERIES];
    let locals = arena.alloc_slice_fill_copy(route.locals, &Data::Null);
    let mut arguments = Default::default();
    let mut resume = 0;
    let response = loop {
        let code = (route.handler)(
            scalars,
            body,
            arena,
            &fetched,
            locals.as_mut_ptr(),
            &mut arguments,
            resume,
        );
        let Some(number) = code.checked_sub(FETCH) else {
            break code;
        };
        let group = &route.groups[number as usize];
        let lease = match (&mut session.lease, session.pool) {
            (Some(lease), _) => lease,
            (lease, Some(pool)) => lease.insert(pool.lease().await?),
            (_, None) => return Err(Response::error(500)),
        };
        lease.begin(route.writes);
        let rows = lease
            .run(&queries[group.clone()], &arguments, session.deadline)
            .await?;
        arguments.clear();
        // In source order, so that the first query that cannot go on decides.
        for (index, rows) in group.clone().zip(rows) {
            let query = &queries[index];
            let value = backend::read(query, &rows?, arena).map_err(|problem| {
                log(&query.place, &problem);
                Response::error(500)
            })?;
            let is_missing = match query.mode {
                Mode::Execute => value == Data::Int(0),
                _ => matches!(value, Data::Null | Data::List([])),
            };
            if let Some(missing) = &query.missing
                && is_missing
            {
                return Ok(missing);
            }
            fetched[index] = Some(value);
        }
        resume = number as usize + 1;
    };
    Ok(&app.responses[response as usize])
}
