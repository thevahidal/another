use std::io;
use std::time::Duration;

use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt};
use tokio::time::{Instant, timeout, timeout_at};

use crate::clock::Date;
use crate::frame::Frame;
use crate::http::{self, MAX_HEAD, Method};
use crate::response::{Connection as ConnectionHeader, Response};
use crate::worker::Context;

const IDLE_TIMEOUT: Duration = Duration::from_secs(60);
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
const STOP_DELAY: Duration = Duration::from_millis(100);
const LINGER_TIMEOUT: Duration = Duration::from_secs(2);
const OUTPUT_SIZE: usize = 16 * 1024;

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
        let app = &context.app;
        let mut frame = Frame::default();
        loop {
            if self.input.is_empty() {
                self.wait_for_request(context).await?;
                self.deadline = Instant::now() + REQUEST_TIMEOUT;
            } else {
                self.read().await?;
            }

            let mut used = 0;
            loop {
                let request = match http::parse(&self.input[used..]) {
                    Ok(Some(request)) => request,
                    Ok(None) => break,
                    Err(status) => {
                        let date = context.clock.date();
                        let response = Response::error(status);
                        self.send(&response, &[], &date, ConnectionHeader::Close, false)
                            .await?;
                        return self.close().await;
                    }
                };
                let found = frame.start(app, &request);
                let is_head = request.method == Method::Head;
                let (keep_alive, http10) = (request.keep_alive, request.http10);
                let (body_len, is_json) = (request.body_len, request.is_json);
                let expect_continue = request.expect_continue;

                used += request.head_len;
                let route = app.route(found);
                let mut late_body = Vec::new();
                let has_arrived = body_len <= self.input.len() - used;
                if has_arrived {
                    used += body_len;
                } else {
                    let is_read = route.is_some_and(|route| route.reads_body);
                    let kept = is_read.then_some(&mut late_body);
                    used = self
                        .receive_body(used, body_len, expect_continue, kept)
                        .await?;
                }

                let has_queries = route.is_some_and(|route| !route.queries.is_empty());
                if has_queries {
                    // Earlier responses should not wait for the database.
                    self.flush().await?;
                }
                let body = if has_arrived {
                    &self.input[used - body_len..used]
                } else {
                    &late_body
                };
                let json = (is_json && body_len > 0).then_some(body);
                let outcome = frame
                    .respond(app, found, json, context.database.as_ref())
                    .await;
                if has_queries {
                    self.deadline = Instant::now() + REQUEST_TIMEOUT;
                }

                let response = match &outcome {
                    Ok(response) => response,
                    Err(failure) => failure,
                };
                let header = match (keep_alive && !context.is_stopping(), http10) {
                    (false, _) => ConnectionHeader::Close,
                    (true, true) => ConnectionHeader::KeepAlive,
                    (true, false) => ConnectionHeader::Default,
                };
                let date = context.clock.date();
                self.send(response, &frame.body, &date, header, is_head)
                    .await?;
                frame.clear();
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
    use crate::app::App;
    use std::sync::Arc;
    use tokio::io::{DuplexStream, duplex};
    use tokio::task::LocalSet;

    const GET: &[u8] = b"GET /x HTTP/1.1\r\nHost: a\r\n\r\n";

    /// Runs `client` against a connection, on a clock that skips ahead when idle.
    async fn with_client<F: Future>(client: impl FnOnce(DuplexStream) -> F) -> F::Output {
        let ir = r#"{"version": 4, "routes": [{"method": "GET", "path": "/x", "inputs": [], "queries": [], "code": [
            {"return": {"status": 200, "headers": [], "body": [{"lit": "hi"}]}}]}]}"#;
        let context = Context::new(Arc::new(App::from_ir(ir).unwrap()));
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
