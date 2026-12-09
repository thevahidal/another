use std::ops::Range;

use bumpalo::Bump;

use crate::checks::Checker;
use crate::compiler::MAX_ITEMS;
use crate::data::{Data, Kind, Literal};
use crate::http::unquote;
use crate::ir;
use crate::json::Parser;
use crate::response::Response;

pub const MAX_PARAMS: usize = 16;
pub const MAX_INPUTS: usize = 32;
/// How deeply a body input's type can nest, which also refuses a dataclass that contains itself.
const MAX_DEPTH: usize = 32;

pub type Params<'a> = [&'a str; MAX_PARAMS];
/// The value of each input.
pub type Scalars<'a> = [Data<'a>; MAX_INPUTS];

pub struct Input {
    source: Source,
    name: String,
    pub kind: Kind,
    nullable: bool,
    /// The input is required without one.
    default: Option<Literal>,
    /// For a body input that is a dataclass or a list.
    shape: Option<Shape>,
    checker: Option<Checker>,
}

/// The type of a nested input, with its dataclasses looked up.
enum Shape {
    Scalar(Kind),
    Optional(Box<Shape>),
    List(Box<Shape>),
    Object(&'static ir::Dataclass, Vec<Shape>),
    /// A field that must also satisfy a check.
    Checked(Box<Shape>, Checker),
}

impl Shape {
    fn new(kind: &ir::Type, types: &[ir::Dataclass], depth: usize) -> Result<Self, String> {
        if depth > MAX_DEPTH {
            return Err("nested too deeply".to_string());
        }
        Ok(match kind {
            ir::Type::Scalar(kind) => Shape::Scalar(*kind),
            ir::Type::Optional(inner) => {
                Shape::Optional(Box::new(Shape::new(inner, types, depth + 1)?))
            }
            ir::Type::List(inner) => Shape::List(Box::new(Shape::new(inner, types, depth + 1)?)),
            ir::Type::Dataclass(index) => {
                let dataclass = types
                    .get(*index)
                    .ok_or_else(|| format!("unknown type {index}"))?;
                let mut fields = Vec::new();
                for (index, ((name, kind), default)) in
                    dataclass.fields.iter().zip(&dataclass.defaults).enumerate()
                {
                    let mut shape = Shape::new(kind, types, depth + 1)?;
                    if let Some(check) = &dataclass.checks[index] {
                        let checker = Checker::new(check.clone())
                            .map_err(|error| format!("{}.{name}: {error}", dataclass.name))?;
                        if let Some(default) = default
                            && let Some(value) = shape.read(default.scalar())
                            && let Err(problem) = checker.check(&value)
                        {
                            return Err(format!(
                                "the default of {}.{name} is invalid: {problem}",
                                dataclass.name
                            ));
                        }
                        shape = Shape::Checked(Box::new(shape), checker);
                    }
                    if let Some(default) = default
                        && shape.read(default.scalar()).is_none()
                    {
                        return Err(format!(
                            "the default of {}.{name} does not fit",
                            dataclass.name
                        ));
                    }
                    fields.push(shape);
                }
                Shape::Object(Box::leak(Box::new(dataclass.clone())), fields)
            }
        })
    }

    /// The value of a default.
    fn read<'a>(&self, value: Data<'a>) -> Option<Data<'a>> {
        match (self, value) {
            (Shape::Optional(_), Data::Null) => Some(Data::Null),
            (Shape::Optional(inner), _) => inner.read(value),
            (Shape::Scalar(kind), _) => kind.read(value),
            (Shape::Checked(inner, _), _) => inner.read(value),
            _ => None,
        }
    }

    fn expected(&self) -> String {
        match self {
            Shape::Scalar(kind) => format!("expected {}", kind.name()),
            Shape::Optional(inner) => inner.expected(),
            Shape::List(_) => "expected list".to_string(),
            Shape::Object(..) => "expected object".to_string(),
            Shape::Checked(inner, _) => inner.expected(),
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Source {
    /// The index of the path param.
    Path(usize),
    Query,
    Body,
    Header,
    Cookie,
    Bearer,
}

impl Input {
    pub fn new(
        input: ir::Input,
        param_names: &[&str],
        types: &[ir::Dataclass],
    ) -> Result<Self, String> {
        let source = match input.source {
            ir::Source::Query => Source::Query,
            ir::Source::Body => Source::Body,
            ir::Source::Header => Source::Header,
            ir::Source::Cookie => Source::Cookie,
            ir::Source::Bearer => Source::Bearer,
            ir::Source::Path => param_names
                .iter()
                .position(|name| *name == input.name)
                .map(Source::Path)
                .ok_or_else(|| format!("unknown path input {:?}", input.name))?,
        };
        let unsupported = || format!("unsupported type for input {:?}", input.name);
        let (kind, nullable, shape) = match input.kind.scalar() {
            Some((kind, nullable)) => (kind, nullable, None),
            None if source == Source::Body => {
                let shape = Shape::new(&input.kind, types, 0)
                    .map_err(|error| format!("input {:?}: {error}", input.name))?;
                let nullable = matches!(shape, Shape::Optional(_));
                (Kind::Str, nullable, Some(shape))
            }
            None => return Err(unsupported()),
        };
        if shape.is_some()
            && input
                .default
                .as_ref()
                .is_some_and(|default| default.scalar() != Data::Null)
        {
            return Err(unsupported());
        }
        let checker = input
            .check
            .map(Checker::new)
            .transpose()
            .map_err(|error| format!("input {:?}: {error}", input.name))?;
        let input = Input {
            source,
            name: input.name,
            kind,
            nullable,
            default: input.default,
            shape,
            checker,
        };
        if let Some(default) = &input.default
            && !input.accepts(default.scalar())
        {
            let (name, kind) = (&input.name, kind.name());
            return Err(format!("the default of {name:?} is not a {kind}"));
        }
        if let (Some(default), Some(checker)) = (&input.default, &input.checker)
            && let Err(problem) = checker.check(&default.scalar())
        {
            return Err(format!(
                "the default of {:?} is invalid: {problem}",
                input.name
            ));
        }
        Ok(input)
    }

    fn accepts(&self, scalar: Data) -> bool {
        self.read(scalar).is_some()
    }

    fn read<'a>(&self, scalar: Data<'a>) -> Option<Data<'a>> {
        match scalar {
            Data::Null => self.nullable.then_some(Data::Null),
            _ if self.shape.is_some() => Some(scalar),
            _ => self.kind.read(scalar),
        }
    }

    pub fn reads_body(&self) -> bool {
        self.source == Source::Body
    }

    pub fn reads_headers(&self) -> bool {
        matches!(
            self.source,
            Source::Header | Source::Cookie | Source::Bearer
        )
    }

    fn error(&self, problem: &str) -> Response {
        self.error_at(&format!(": {problem}"))
    }

    /// `problem` starts with the place inside the input, like `[2].quantity: required`.
    fn error_at(&self, problem: &str) -> Response {
        let source = match self.source {
            Source::Path(_) => "path",
            Source::Query => "query",
            Source::Body => "body",
            Source::Header | Source::Bearer => "header",
            Source::Cookie => "cookie",
        };
        Response::error_message(422, &format!("{source}.{}{problem}", self.name))
    }
}

/// What the request has for one input. Text is a range of the text buffer.
#[derive(Clone, Debug, PartialEq)]
pub enum Found {
    Nothing,
    Null,
    Bool(bool),
    Int(i64),
    Float(f64),
    Text(Range<usize>),
    /// A list, an object, or anything else that is never valid.
    Other,
    /// A nested input, read already. Its error has the place inside the input.
    Nested(Result<usize, String>),
}

/// Reads the inputs into `scalars`, or returns the error response.
/// `text` holds the decoded strings, and `body` is `None` when it counts as `{}`.
#[allow(clippy::too_many_arguments)]
pub fn read<'a>(
    inputs: &'a [Input],
    params: &Params<'a>,
    query: &[u8],
    headers: &[u8],
    body: Option<&[u8]>,
    scratch: &mut Vec<u8>,
    text: &'a mut String,
    arena: &'a Bump,
    scalars: &mut Scalars<'a>,
) -> Result<(), Response> {
    if inputs.is_empty() {
        return Ok(());
    }
    let mut found = [const { Found::Nothing }; MAX_INPUTS];
    text.clear();

    let mut body_is_object = true;
    let mut nested = Vec::new();
    if let Some(body) = body
        && inputs.iter().any(Input::reads_body)
    {
        body_is_object = read_body(inputs, body, text, arena, &mut found, &mut nested)
            .ok_or_else(|| Response::error_message(400, "Invalid JSON body"))?;
    }
    read_query(inputs, query, scratch, text, &mut found);
    read_headers(inputs, headers, text, &mut found);

    let text: &'a str = text;
    for ((input, found), value) in inputs.iter().zip(found).zip(scalars) {
        if input.source == Source::Body && !body_is_object {
            return Err(Response::error_message(422, "body: expected object"));
        }
        let scalar = match (input.source, found) {
            (Source::Path(index), _) => input.kind.parse(params[index]),
            (Source::Bearer, Found::Nothing) => {
                return Err(Response::error_message(401, "Bearer token required"));
            }
            (_, Found::Nothing) => {
                let default = input.default.as_ref();
                let default = default.ok_or_else(|| input.error("required"))?;
                Some(default.scalar())
            }
            (Source::Query | Source::Header | Source::Cookie, Found::Text(range)) => {
                input.kind.parse(&text[range])
            }
            (_, Found::Text(range)) => Some(Data::Text(&text[range])),
            (_, Found::Null) => Some(Data::Null),
            (_, Found::Bool(value)) => Some(Data::Bool(value)),
            (_, Found::Int(value)) => Some(Data::Int(value)),
            (_, Found::Float(value)) => Some(Data::Float(value)),
            (_, Found::Other) => None,
            (_, Found::Nested(Ok(index))) => Some(nested[index]),
            (_, Found::Nested(Err(problem))) => return Err(input.error_at(&problem)),
        };
        let expected = || match &input.shape {
            Some(shape) => shape.expected(),
            None => format!("expected {}", input.kind.name()),
        };
        *value = scalar
            .and_then(|scalar| input.read(scalar))
            .ok_or_else(|| input.error(&expected()))?;
        if let Some(checker) = &input.checker {
            checker
                .check(value)
                .map_err(|problem| input.error(&problem))?;
        }
    }
    Ok(())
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

/// Reads header and cookie inputs. The first header with a name wins.
fn read_headers(inputs: &[Input], headers: &[u8], text: &mut String, found: &mut [Found]) {
    if !inputs.iter().any(Input::reads_headers) {
        return;
    }
    for line in headers.split(|&byte| byte == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        let Some(colon) = memchr::memchr(b':', line) else {
            continue;
        };
        let (name, value) = (&line[..colon], line[colon + 1..].trim_ascii());
        for (index, input) in inputs.iter().enumerate() {
            let value = match input.source {
                Source::Header if name.eq_ignore_ascii_case(input.name.as_bytes()) => Some(value),
                Source::Bearer if name.eq_ignore_ascii_case(b"authorization") => bearer(value),
                Source::Cookie if name.eq_ignore_ascii_case(b"cookie") => {
                    cookie(value, input.name.as_bytes())
                }
                _ => None,
            };
            if let Some(value) = value
                && found[index] == Found::Nothing
            {
                found[index] = match std::str::from_utf8(value) {
                    Ok(value) => {
                        let start = text.len();
                        text.push_str(value);
                        Found::Text(start..text.len())
                    }
                    Err(_) => Found::Other,
                };
            }
        }
    }
}

fn bearer(value: &[u8]) -> Option<&[u8]> {
    let (scheme, token) = value.split_at_checked(7)?;
    let token = token.trim_ascii();
    (scheme.eq_ignore_ascii_case(b"bearer ") && !token.is_empty()).then_some(token)
}

/// The value of one cookie in a `cookie` header, without its quotes.
fn cookie<'a>(header: &'a [u8], name: &[u8]) -> Option<&'a [u8]> {
    header.split(|&byte| byte == b';').find_map(|pair| {
        let pair = pair.trim_ascii();
        let value = pair.strip_prefix(name)?.strip_prefix(b"=")?;
        Some(
            value
                .strip_prefix(b"\"")
                .and_then(|value| value.strip_suffix(b"\""))
                .unwrap_or(value),
        )
    })
}

/// Returns whether the body is an object, or `None` when it is not valid JSON.
fn read_body<'a>(
    inputs: &'a [Input],
    body: &[u8],
    text: &mut String,
    arena: &'a Bump,
    found: &mut [Found],
    nested: &mut Vec<Data<'a>>,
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
        match index.map(|index| (index, &inputs[index].shape)) {
            Some((index, Some(shape))) => {
                let mut reader = Reader {
                    parser: &mut parser,
                    text,
                    arena,
                    path: Vec::new(),
                    problem: None,
                };
                let value = reader.read(shape)?;
                found[index] = Found::Nested(match reader.problem {
                    Some(problem) => Err(problem),
                    None => {
                        nested.push(value);
                        Ok(nested.len() - 1)
                    }
                });
            }
            Some((index, None)) => found[index] = parser.value(text)?,
            None => {
                parser.value(text)?;
                text.truncate(start);
            }
        }
        more = parser.next_key()?;
    }
    parser.end().map(|()| true)
}

/// Reads a nested value by its shape. `None` is invalid JSON. A value of the wrong type
/// is skipped, and the first one is the problem, with its place.
struct Reader<'p, 'b, 'a> {
    parser: &'p mut Parser<'b>,
    text: &'p mut String,
    arena: &'a Bump,
    /// Where the value being read is, like `.lines[2]`, as field names and indexes.
    path: Vec<Step<'a>>,
    problem: Option<String>,
}

enum Step<'a> {
    Field(&'a str),
    Item(usize),
}

impl<'a> Reader<'_, '_, 'a> {
    fn read(&mut self, shape: &'a Shape) -> Option<Data<'a>> {
        match shape {
            Shape::Optional(_) if self.parser.starts_null() => self.skip(),
            Shape::Optional(inner) => self.read(inner),
            Shape::Checked(inner, checker) => {
                let value = self.read(inner)?;
                if let Err(problem) = checker.check(&value) {
                    self.wrong(&problem);
                }
                Some(value)
            }
            Shape::List(item) if self.parser.starts_list() => self.list(item),
            Shape::Object(dataclass, fields) if self.parser.starts_object() => {
                self.object(dataclass, fields)
            }
            Shape::Scalar(kind) if !self.parser.starts_list() && !self.parser.starts_object() => {
                let start = self.text.len();
                let value = match self.parser.value(self.text)? {
                    Found::Text(range) => Data::Text(self.arena.alloc_str(&self.text[range])),
                    Found::Int(value) => Data::Int(value),
                    Found::Float(value) => Data::Float(value),
                    Found::Bool(value) => Data::Bool(value),
                    _ => Data::Null,
                };
                self.text.truncate(start);
                let value = kind.read(value);
                if value.is_none() {
                    self.wrong(&shape.expected());
                }
                Some(value.unwrap_or(Data::Null))
            }
            _ => {
                self.wrong(&shape.expected());
                self.skip()
            }
        }
    }

    fn list(&mut self, item: &'a Shape) -> Option<Data<'a>> {
        let mut items = bumpalo::collections::Vec::new_in(self.arena);
        let mut more = self.parser.first_item()?;
        while more {
            if items.len() == MAX_ITEMS {
                self.wrong(&format!("at most {MAX_ITEMS} items"));
                self.skip()?;
            } else {
                self.path.push(Step::Item(items.len()));
                items.push(self.read(item)?);
                self.path.pop();
            }
            more = self.parser.next_item()?;
        }
        Some(Data::List(items.into_bump_slice()))
    }

    fn object(&mut self, dataclass: &'a ir::Dataclass, fields: &'a [Shape]) -> Option<Data<'a>> {
        let values = self.arena.alloc_slice_fill_copy(fields.len(), Data::Null);
        let is_found = self.arena.alloc_slice_fill_copy(fields.len(), false);
        let mut more = self.parser.first_key()?;
        while more {
            let start = self.text.len();
            let is_unicode = self.parser.key(self.text)?;
            let key = &self.text[start..];
            let index = dataclass
                .fields
                .iter()
                .position(|(name, _)| is_unicode && name == key);
            self.text.truncate(start);
            match index {
                Some(index) => {
                    self.path.push(Step::Field(&dataclass.fields[index].0));
                    values[index] = self.read(&fields[index])?;
                    self.path.pop();
                    is_found[index] = true;
                }
                None => {
                    self.skip()?;
                }
            }
            more = self.parser.next_key()?;
        }
        for (index, default) in dataclass.defaults.iter().enumerate() {
            match default {
                _ if is_found[index] => {}
                Some(default) => {
                    values[index] = fields[index]
                        .read(default.scalar())
                        .expect("checked at startup");
                }
                None => {
                    self.path.push(Step::Field(&dataclass.fields[index].0));
                    self.wrong("required");
                    self.path.pop();
                }
            }
        }
        Some(Data::Object(dataclass, values))
    }

    fn skip(&mut self) -> Option<Data<'a>> {
        let start = self.text.len();
        self.parser.value(self.text)?;
        self.text.truncate(start);
        Some(Data::Null)
    }

    fn wrong(&mut self, problem: &str) {
        if self.problem.is_some() {
            return;
        }
        let mut place = String::new();
        for step in &self.path {
            match step {
                Step::Field(name) => place += &format!(".{name}"),
                Step::Item(index) => place += &format!("[{index}]"),
            }
        }
        self.problem = Some(format!("{place}: {problem}"));
    }
}
