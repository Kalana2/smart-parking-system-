//! Passes a request on to a service. Only what the caller names goes along: never the token or other headers of the client.

use std::time::Duration;

use axum::{
    body::{Body, Bytes},
    http::{
        HeaderValue, Method, Request, Uri,
        header::{CONTENT_LENGTH, CONTENT_TYPE},
        uri::Authority,
    },
    response::Response,
};
use http_body_util::{BodyExt, Limited};
use hyper_util::{
    client::legacy::{Client, connect::HttpConnector},
    rt::TokioExecutor,
};

const MAX_ANSWER: usize = 8 * 1024 * 1024;

#[derive(Debug, Clone, Copy, thiserror::Error, PartialEq, Eq)]
pub enum Failure {
    #[error("a service is not reachable")]
    Unreachable,
    #[error("a service did not answer in time")]
    TooSlow,
    #[error("a service gave an unusable answer")]
    Unusable, // cut off, or over MAX_ANSWER
}

pub struct Call<'a> {
    pub service: &'a Authority,
    pub method: Method,
    /// Written by the gateway, starting with "/".
    pub path: &'a str,
    pub query: Option<&'a str>,
    pub content_type: Option<HeaderValue>,
    pub body: Bytes,
}

pub struct Proxy {
    client: Client<HttpConnector, Body>,
    timeout: Duration,
}

impl Proxy {
    pub fn new(timeout: Duration) -> Self {
        // No idle connections are kept: a service that restarts would leave dead ones, and the next request on one would fail.
        let client = Client::builder(TokioExecutor::new()).pool_max_idle_per_host(0).build_http();
        Self { client, timeout }
    }

    pub async fn send(&self, call: Call<'_>) -> Result<Response, Failure> {
        tokio::time::timeout(self.timeout, self.exchange(call)).await.unwrap_or(Err(Failure::TooSlow))
    }

    async fn exchange(&self, call: Call<'_>) -> Result<Response, Failure> {
        let target = call.query.map_or_else(|| call.path.to_string(), |query| format!("{}?{query}", call.path));
        let uri = Uri::builder().scheme("http").authority(call.service.clone()).path_and_query(target).build();
        let mut request = Request::new(Body::from(call.body));
        let head_only = call.method == Method::HEAD;
        *request.method_mut() = call.method;
        *request.uri_mut() = uri.map_err(|_| Failure::Unreachable)?;
        if let Some(kind) = call.content_type {
            request.headers_mut().insert(CONTENT_TYPE, kind);
        }
        let (head, body) = self.client.request(request).await.map_err(|_| Failure::Unreachable)?.into_parts();
        let body = Limited::new(body, MAX_ANSWER).collect().await.map_err(|_| Failure::Unusable)?.to_bytes();
        let mut answer = Response::new(Body::from(body));
        *answer.status_mut() = head.status;
        if let Some(kind) = head.headers.get(CONTENT_TYPE) {
            answer.headers_mut().insert(CONTENT_TYPE, kind.clone());
        }
        if let Some(length) = head.headers.get(CONTENT_LENGTH).filter(|_| head_only) {
            answer.headers_mut().insert(CONTENT_LENGTH, length.clone());
        }
        Ok(answer)
    }
}
