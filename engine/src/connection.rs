use std::cell::Cell;
use std::io;
use std::sync::Arc;
use std::time::Duration;

use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::sync::Notify;
use tokio::time::{Instant, timeout, timeout_at};

use crate::clock::{Clock, Date};
use crate::compiler::Results;
use crate::database::Pool;
use crate::http::{self, MAX_HEAD, Method};
use crate::inputs::{self, Input};
use crate::response::{Connection as ConnectionHeader, Response};
use crate::router::Router;
use crate::scalar::Scalar;

const IDLE_TIMEOUT: Duration = Duration::from_secs(60);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
const STOP_DELAY: Duration = Duration::from_millis(100);
const LINGER_TIMEOUT: Duration = Duration::from_secs(2);
const OUTPUT_SIZE: usize = 16 * 1024;
/// Larger buffers are given back after a request.
const MAX_KEPT: usize = 64 * 1024;

/// What all connections of one worker share.
pub struct Context {
    router: Arc<Router>,
    clock: Clock,
    /// Present when some route has queries.
    database: Option<Pool>,
    stopping: Cell<bool>,
    stop: Notify,
}

impl Context {
    pub fn new(router: Arc<Router>, database: Option<Pool>) -> Self {
        Context {
            router,
            clock: Clock::new(),
            database,
            stopping: Cell::new(false),
            stop: Notify::new(),
        }
    }

    /// Makes every connection close after its current request.
    pub fn stop(&self) {
        self.stopping.set(true);
        self.stop.notify_waiters();
    }

    async fn stopped(&self) {
        if !self.stopping.get() {
            self.stop.notified().await;
        }
    }
}

/// Serves requests until the client leaves, misbehaves or times out.
pub async fn serve<S: AsyncRead + AsyncWrite + Unpin>(stream: S, context: &Context) {
    let mut connection = Connection {
        stream,
        input: Vec::with_capacity(MAX_HEAD),
        output: Vec::with_capacity(OUTPUT_SIZE),
        deadline: Instant::now(),
    };
    let _ = connection.run(context).await;
}

struct Connection<S> {
    stream: S,
    input: Vec<u8>,
    output: Vec<u8>,
    deadline: Instant,
}

impl<S: AsyncRead + AsyncWrite + Unpin> Connection<S> {
    async fn run(&mut self, context: &Context) -> io::Result<()> {
        let mut scratch = Vec::new();
        let mut path = String::new();
        let mut query = Vec::new();
        let mut late_body = Vec::new();
        let mut text = String::new();
        let mut results = Results::default();
        let mut body = Vec::new();

        loop {
            if self.input.is_empty() {
                self.wait_for_request(context).await?;
                self.deadline = Instant::now() + REQUEST_TIMEOUT;
            } else {
                self.read().await?;
            }

            let mut date = context.clock.date();
            let mut used = 0;
            loop {
                let request = match http::parse(&self.input[used..]) {
                    Ok(Some(request)) => request,
                    Ok(None) => break,
                    Err(status) => {
                        let response = Response::error(status);
                        self.send(&response, &[], &date, ConnectionHeader::Close, false)
                            .await?;
                        return self.close().await;
                    }
                };

                path.clear();
                http::unquote(request.path, false, &mut scratch, &mut path);
                query.clear();
                query.extend_from_slice(request.query);
                let method = request.method;
                let (keep_alive, http10) = (request.keep_alive, request.http10);
                let (body_len, is_json) = (request.body_len, request.is_json);
                let expect_continue = request.expect_continue;

                used += request.head_len;
                let router = &context.router;
                let mut scalars = [Scalar::Null; _];
                let found = router.find(method, &path, &mut scalars);

                let request_body = if body_len <= self.input.len() - used {
                    used += body_len;
                    &self.input[used - body_len..used]
                } else {
                    let is_read =
                        found.is_ok_and(|route| route.inputs.iter().any(Input::reads_body));
                    let kept = is_read.then_some(&mut late_body);
                    used = self
                        .receive_body(used, body_len, expect_continue, kept)
                        .await?;
                    date = context.clock.date();
                    &late_body[..]
                };

                let failure;
                let response = match found {
                    Err(response) => response,
                    Ok(route) => {
                        let json = (is_json && body_len > 0).then_some(request_body);
                        let mut outcome = inputs::read(
                            &route.inputs,
                            &query,
                            json,
                            &mut scratch,
                            &mut text,
                            &mut scalars,
                        );
                        if outcome.is_ok()
                            && let Some(database) = &context.database
                            && let queries @ [_, ..] = router.queries(route)
                        {
                            // Earlier responses should not wait for the database.
                            self.flush().await?;
                            outcome = database.run(queries, &scalars, &mut results).await;
                            date = context.clock.date();
                            self.deadline = Instant::now() + REQUEST_TIMEOUT;
                        }
                        match outcome {
                            Ok(()) => router.run(route, &scalars, &results, &mut body),
                            Err(response) => {
                                failure = response;
                                &failure
                            }
                        }
                    }
                };

                let header = match (keep_alive && !context.stopping.get(), http10) {
                    (false, _) => ConnectionHeader::Close,
                    (true, true) => ConnectionHeader::KeepAlive,
                    (true, false) => ConnectionHeader::Default,
                };
                self.send(response, &body, &date, header, method == Method::Head)
                    .await?;
                for buffer in results.iter_mut().chain([&mut body, &mut late_body]) {
                    buffer.clear();
                    buffer.shrink_to(MAX_KEPT);
                }
                text.clear();
                text.shrink_to(MAX_KEPT);
                if header == ConnectionHeader::Close {
                    return self.close().await;
                }
                self.deadline = Instant::now() + REQUEST_TIMEOUT;
            }

            self.flush().await?;
            if used > 0 {
                self.input.drain(..used);
                self.deadline = Instant::now() + REQUEST_TIMEOUT;
            }
        }
    }

    async fn wait_for_request(&mut self, context: &Context) -> io::Result<()> {
        self.deadline = Instant::now() + IDLE_TIMEOUT;
        tokio::select! {
            biased;
            result = self.read() => return result,
            _ = context.stopped() => {}
        }
        // A request may already be on its way.
        self.deadline = Instant::now() + STOP_DELAY;
        self.read().await
    }

    /// Reads a body that has not fully arrived, adding it to `kept` or discarding it.
    /// Returns where it ends in `input`.
    async fn receive_body(
        &mut self,
        start: usize,
        length: usize,
        expect_continue: bool,
        mut kept: Option<&mut Vec<u8>>,
    ) -> io::Result<usize> {
        let mut keep = |bytes: &[u8]| {
            if let Some(kept) = &mut kept {
                kept.extend_from_slice(bytes);
            }
        };
        let arrived = self.input.len() - start;
        if expect_continue && arrived == 0 {
            self.output
                .extend_from_slice(b"HTTP/1.1 100 Continue\r\n\r\n");
        }
        self.flush().await?;

        let mut missing = length - arrived;
        keep(&self.input[start..]);
        self.input.clear();
        self.read().await?;
        while missing > self.input.len() {
            missing -= self.input.len();
            keep(&self.input);
            self.input.clear();
            self.read().await?;
        }
        keep(&self.input[..missing]);
        Ok(missing)
    }

    async fn read(&mut self) -> io::Result<()> {
        match timeout_at(self.deadline, self.stream.read_buf(&mut self.input)).await?? {
            0 => Err(io::ErrorKind::UnexpectedEof.into()),
            _ => Ok(()),
        }
    }

    async fn send(
        &mut self,
        response: &Response,
        written_body: &[u8],
        date: &Date,
        header: ConnectionHeader,
        head_only: bool,
    ) -> io::Result<()> {
        let body = response.body.as_deref().unwrap_or(written_body);
        response.write_head(&mut self.output, body.len(), date, header);
        let body = if head_only { &[] } else { body };
        if self.output.len() + body.len() <= OUTPUT_SIZE {
            self.output.extend_from_slice(body);
            return Ok(());
        }
        self.flush().await?;
        timeout_at(self.deadline, self.stream.write_all(body)).await?
    }

    async fn flush(&mut self) -> io::Result<()> {
        timeout_at(self.deadline, self.stream.write_all(&self.output)).await??;
        self.output.clear();
        Ok(())
    }

    /// Closing with unread input would reset the connection and could lose the response.
    async fn close(&mut self) -> io::Result<()> {
        self.flush().await?;
        self.stream.shutdown().await?;
        timeout(LINGER_TIMEOUT, async {
            loop {
                self.input.clear();
                if self.stream.read_buf(&mut self.input).await? == 0 {
                    return Ok(());
                }
            }
        })
        .await?
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{DuplexStream, duplex};
    use tokio::task::LocalSet;

    const GET: &[u8] = b"GET /x HTTP/1.1\r\nHost: a\r\n\r\n";

    /// Runs `client` against a connection, on a clock that skips ahead when idle.
    async fn with_client<F: Future>(client: impl FnOnce(DuplexStream) -> F) -> F::Output {
        let ir = r#"{"version": 4, "routes": [{"method": "GET", "path": "/x", "inputs": [], "queries": [], "code": [
            {"return": {"status": 200, "headers": [], "body": [{"lit": "hi"}]}}]}]}"#;
        let context = Context::new(Arc::new(Router::from_ir(ir).unwrap()), None);
        let (near, far) = duplex(64 * 1024);
        LocalSet::new()
            .run_until(async move {
                tokio::task::spawn_local(async move { serve(far, &context).await });
                client(near).await
            })
            .await
    }

    #[tokio::test(start_paused = true)]
    async fn closes_idle_connections() {
        with_client(|mut stream| async move {
            let start = Instant::now();
            assert_eq!(stream.read(&mut [0; 16]).await.unwrap(), 0);
            assert_eq!(start.elapsed().as_secs(), IDLE_TIMEOUT.as_secs());
        })
        .await;
    }

    #[tokio::test(start_paused = true)]
    async fn trickling_a_request_does_not_extend_its_deadline() {
        with_client(|mut stream| async move {
            let start = Instant::now();
            for byte in &GET[..GET.len() - 1] {
                if stream.write_all(&[*byte]).await.is_err() {
                    break;
                }
                tokio::time::sleep(Duration::from_secs(5)).await;
            }
            assert_eq!(stream.read(&mut [0; 16]).await.unwrap(), 0);
            assert!(start.elapsed() < REQUEST_TIMEOUT + Duration::from_secs(10));
        })
        .await;
    }

    #[tokio::test(start_paused = true)]
    async fn each_pipelined_request_has_its_own_deadline() {
        with_client(|mut stream| async move {
            let half = b"GET /x HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\n\r\n1";
            stream.write_all(half).await.unwrap();
            for _ in 0..2 * REQUEST_TIMEOUT.as_secs() {
                tokio::time::sleep(Duration::from_secs(1)).await;
                stream.write_all(&[b"2", &half[..]].concat()).await.unwrap();
                let mut response = [0; 256];
                let length = stream.read(&mut response).await.unwrap();
                assert!(response[..length].ends_with(b"\r\n\r\nhi"));
            }
        })
        .await;
    }

    #[tokio::test(start_paused = true)]
    async fn stays_open_between_requests() {
        with_client(|mut stream| async move {
            for _ in 0..3 {
                stream.write_all(GET).await.unwrap();
                let mut response = [0; 256];
                let length = stream.read(&mut response).await.unwrap();
                assert!(response[..length].ends_with(b"\r\n\r\nhi"));
                tokio::time::sleep(IDLE_TIMEOUT - Duration::from_secs(1)).await;
            }
        })
        .await;
    }
}
