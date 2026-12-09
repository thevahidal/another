use std::ops::Range;

use crate::http::unquote;
use crate::ir;
use crate::json::Parser;
use crate::response::Response;
use crate::scalar::{Kind, Literal, Scalar};

pub const MAX_PARAMS: usize = 16;
pub const MAX_INPUTS: usize = 32;
/// The Python framework refuses longer integers in the path and query.
const MAX_INT_TEXT: usize = 4000;

/// The path params as text, followed by the typed inputs.
pub type Scalars<'a> = [Scalar<'a>; MAX_PARAMS + MAX_INPUTS];

pub struct Input {
    source: Source,
    name: String,
    pub kind: Kind,
    nullable: bool,
    required: bool,
    default: Option<Literal>,
}

#[derive(Clone, Copy, PartialEq)]
enum Source {
    /// The index of the path param.
    Path(usize),
    Query,
    Body,
}

impl Input {
    pub fn new(input: ir::Input, param_names: &[&str]) -> Result<Self, String> {
        let source = match input.source {
            ir::Source::Query => Source::Query,
            ir::Source::Body => Source::Body,
            ir::Source::Path => param_names
                .iter()
                .position(|name| *name == input.name)
                .map(Source::Path)
                .ok_or_else(|| format!("unknown path input {:?}", input.name))?,
        };
        let has_valid_default = match &input.default {
            Some(default) => input.kind.accepts(default.scalar()),
            None => input.required || input.nullable,
        };
        if !has_valid_default {
            return Err(format!(
                "the default of {:?} is not a {}",
                input.name,
                input.kind.name()
            ));
        }
        Ok(Input {
            source,
            name: input.name,
            kind: input.kind,
            nullable: input.nullable,
            required: input.required,
            default: input.default,
        })
    }

    pub fn reads_body(&self) -> bool {
        self.source == Source::Body
    }

    fn error(&self, problem: &str) -> Response {
        let source = match self.source {
            Source::Path(_) => "path",
            Source::Query => "query",
            Source::Body => "body",
        };
        Response::error_message(422, &format!("{source}.{}: {problem}", self.name))
    }
}

/// What the request has for one input. Text is a range of the text buffer.
#[derive(Clone, Debug, PartialEq)]
pub enum Found {
    Nothing,
    Null,
    Bool(bool),
    Int(i64),
    Text(Range<usize>),
    /// A list, an object, or anything else that is never valid.
    Other,
}

/// Reads the inputs into `scalars`, or returns the error response.
/// `text` holds the decoded strings, and `body` is `None` when it counts as `{}`.
pub fn read<'a>(
    inputs: &'a [Input],
    query: &[u8],
    body: Option<&[u8]>,
    scratch: &mut Vec<u8>,
    text: &'a mut String,
    scalars: &mut Scalars<'a>,
) -> Result<(), Response> {
    if inputs.is_empty() {
        return Ok(());
    }
    let mut found = [const { Found::Nothing }; MAX_INPUTS];
    text.clear();

    let mut body_is_object = true;
    if let Some(body) = body
        && inputs.iter().any(Input::reads_body)
    {
        body_is_object = read_body(inputs, body, text, &mut found)
            .ok_or_else(|| Response::error_message(400, "Invalid JSON body"))?;
    }
    read_query(inputs, query, scratch, text, &mut found);

    let text: &'a str = text;
    let (params, values) = scalars.split_at_mut(MAX_PARAMS);
    for ((input, found), value) in inputs.iter().zip(found).zip(values) {
        if input.source == Source::Body && !body_is_object {
            return Err(Response::error_message(422, "body: expected object"));
        }
        let scalar = match (input.source, found) {
            (Source::Path(index), _) => parse_text(params[index], input.kind),
            (_, Found::Nothing) if input.required => return Err(input.error("required")),
            (_, Found::Nothing) => {
                *value = input.default.as_ref().map_or(Scalar::Null, Literal::scalar);
                continue;
            }
            (Source::Query, Found::Text(range)) => {
                parse_text(Scalar::Text(&text[range]), input.kind)
            }
            (_, Found::Text(range)) => Some(Scalar::Text(&text[range])),
            (_, Found::Null) if input.nullable => Some(Scalar::Null),
            (_, Found::Bool(value)) => Some(Scalar::Bool(value)),
            (_, Found::Int(value)) => Some(Scalar::Int(value)),
            (_, Found::Null | Found::Other) => None,
        };
        *value = scalar
            .filter(|&scalar| scalar == Scalar::Null || input.kind.accepts(scalar))
            .ok_or_else(|| input.error(&format!("expected {}", input.kind.name())))?;
    }
    Ok(())
}

fn parse_text(scalar: Scalar, kind: Kind) -> Option<Scalar> {
    match (kind, scalar) {
        (Kind::Int, Scalar::Text(text)) if !text.starts_with('+') && text.len() <= MAX_INT_TEXT => {
            text.parse().ok().map(Scalar::Int)
        }
        (Kind::Bool, Scalar::Text("true")) => Some(Scalar::Bool(true)),
        (Kind::Bool, Scalar::Text("false")) => Some(Scalar::Bool(false)),
        (Kind::Str, text) => Some(text),
        _ => None,
    }
}

/// Like `parse_qsl(query, keep_blank_values=True)`, where the last value wins.
fn read_query(
    inputs: &[Input],
    query: &[u8],
    scratch: &mut Vec<u8>,
    text: &mut String,
    found: &mut [Found],
) {
    if !inputs.iter().any(|input| input.source == Source::Query) {
        return;
    }
    for pair in query.split(|&byte| byte == b'&') {
        if pair.is_empty() {
            continue;
        }
        let equals = memchr::memchr(b'=', pair);
        let (name, value) = match equals {
            Some(index) => (&pair[..index], &pair[index + 1..]),
            None => (pair, &b""[..]),
        };
        let start = text.len();
        unquote(name, true, scratch, text);
        let index = inputs
            .iter()
            .position(|input| input.source == Source::Query && input.name == text[start..]);
        text.truncate(start);
        if let Some(index) = index {
            unquote(value, true, scratch, text);
            found[index] = Found::Text(start..text.len());
        }
    }
}

/// Returns whether the body is an object, or `None` when it is not valid JSON.
fn read_body(
    inputs: &[Input],
    body: &[u8],
    text: &mut String,
    found: &mut [Found],
) -> Option<bool> {
    let mut parser = Parser::new(body)?;
    if !parser.starts_object() {
        parser.value(text)?;
        return parser.end().map(|()| false);
    }
    let mut more = parser.first_key()?;
    while more {
        let start = text.len();
        let is_unicode = parser.key(text)?;
        let index = inputs
            .iter()
            .position(|input| is_unicode && input.reads_body() && input.name == text[start..]);
        text.truncate(start);
        let value = parser.value(text)?;
        match index {
            Some(index) => found[index] = value,
            None => text.truncate(start),
        }
        more = parser.next_key()?;
    }
    parser.end().map(|()| true)
}
