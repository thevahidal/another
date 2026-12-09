use cranelift::codegen::ir::{FuncRef, Inst};
use cranelift::prelude::*;
use cranelift_jit::{JITBuilder, JITModule};
use cranelift_module::{FuncId, Linkage, Module, default_libcall_names};

use crate::inputs::Scalars;
use crate::ir::{Dataclass, Expression, Headers, Route, Statement};
use crate::json;
use crate::response::Response;
use crate::scalar::{Literal, Scalar};

pub const MAX_QUERIES: usize = 16;

/// The JSON of each query's result.
pub type Results = [Vec<u8>; MAX_QUERIES];

/// A compiled handler. It writes the body, unless that is constant, and returns
/// the index of its response.
pub type Handler = extern "C" fn(&Scalars<'_>, &Results, &mut Vec<u8>) -> u32;

// Machine code only passes these references along as addresses and never looks inside.
extern "C" fn equal(left: &Scalar, right: &Scalar) -> bool {
    left == right
}

extern "C" fn write_literal(body: &mut Vec<u8>, text: &&str) {
    body.extend_from_slice(text.as_bytes());
}

extern "C" fn write_scalar(body: &mut Vec<u8>, scalar: &Scalar) {
    scalar.write_json(body);
}

extern "C" fn scalar_is_none(scalar: &Scalar) -> bool {
    *scalar == Scalar::Null
}

extern "C" fn result_is_none(result: &Vec<u8>) -> bool {
    result == b"null"
}

extern "C" fn write_result(body: &mut Vec<u8>, result: &Vec<u8>) {
    body.extend_from_slice(result);
}

/// The functions above, as machine code refers to them.
#[derive(Clone, Copy, Debug)]
enum Helper {
    Equal,
    WriteLiteral,
    WriteScalar,
    ScalarIsNone,
    WriteResult,
    ResultIsNone,
}

impl Helper {
    const ALL: [Helper; 6] = [
        Helper::Equal,
        Helper::WriteLiteral,
        Helper::WriteScalar,
        Helper::ScalarIsNone,
        Helper::WriteResult,
        Helper::ResultIsNone,
    ];

    /// The address, the number of arguments and the type returned.
    fn describe(self) -> (*const u8, usize, Option<Type>) {
        match self {
            Helper::Equal => (equal as *const u8, 2, Some(types::I8)),
            Helper::WriteLiteral => (write_literal as *const u8, 2, None),
            Helper::WriteScalar => (write_scalar as *const u8, 2, None),
            Helper::ScalarIsNone => (scalar_is_none as *const u8, 1, Some(types::I8)),
            Helper::WriteResult => (write_result as *const u8, 2, None),
            Helper::ResultIsNone => (result_is_none as *const u8, 1, Some(types::I8)),
        }
    }
}

/// Compiles handlers to machine code, collecting the responses they can return.
pub struct Compiler {
    module: JITModule,
    /// By `Helper`.
    helpers: Vec<FuncId>,
    handlers: Vec<FuncId>,
    responses: Vec<Response>,
}

impl Compiler {
    pub fn new() -> Result<Self, String> {
        let flags = [("opt_level", "speed")];
        let mut builder =
            JITBuilder::with_flags(&flags, default_libcall_names()).map_err(to_string)?;
        for helper in Helper::ALL {
            builder.symbol(format!("{helper:?}"), helper.describe().0);
        }

        let mut module = JITModule::new(builder);
        let helpers = Helper::ALL
            .into_iter()
            .map(|helper| {
                let (_, pointers, returns) = helper.describe();
                let signature = signature(&module, pointers, returns);
                module
                    .declare_function(&format!("{helper:?}"), Linkage::Import, &signature)
                    .map_err(to_string)
            })
            .collect::<Result<_, _>>()?;
        Ok(Compiler {
            module,
            helpers,
            handlers: Vec::new(),
            responses: Vec::new(),
        })
    }

    pub fn add(&mut self, route: &Route, types: &[Dataclass]) -> Result<(), String> {
        if route.queries.len() > MAX_QUERIES {
            return Err(format!("more than {MAX_QUERIES} queries"));
        }
        let mut context = self.module.make_context();
        context.func.signature = signature(&self.module, 3, Some(types::I32));
        let mut builder_context = FunctionBuilderContext::new();
        let mut builder = FunctionBuilder::new(&mut context.func, &mut builder_context);

        let entry = builder.create_block();
        builder.append_block_params_for_function_params(entry);
        builder.switch_to_block(entry);

        let helpers = self
            .helpers
            .iter()
            .map(|&id| self.module.declare_func_in_func(id, builder.func))
            .collect();
        let mut function = FunctionCompiler {
            scalars: builder.block_params(entry)[0],
            results: builder.block_params(entry)[1],
            body: builder.block_params(entry)[2],
            pointer: self.module.target_config().pointer_type(),
            helpers,
            builder,
            route,
            types,
            responses: &mut self.responses,
        };
        if !function.block(&route.code)? {
            return Err("every path must end in a return or abort".to_string());
        }
        function.builder.seal_all_blocks();
        function.builder.finalize(self.module.target_config());

        let id = self
            .module
            .declare_anonymous_function(&context.func.signature)
            .map_err(to_string)?;
        self.module
            .define_function(id, &mut context)
            .map_err(to_string)?;
        self.handlers.push(id);
        Ok(())
    }

    /// Returns the handlers in the order they were added.
    pub fn finish(mut self) -> Result<(Vec<Handler>, Vec<Response>), String> {
        self.module.finalize_definitions().map_err(to_string)?;
        let handlers = self
            .handlers
            .iter()
            .map(|&id| {
                let code = self.module.get_finalized_function(id);
                // SAFETY: `add` gave the code this signature, and Cranelift never frees it.
                unsafe { std::mem::transmute::<*const u8, Handler>(code) }
            })
            .collect();
        Ok((handlers, self.responses))
    }
}

/// Every function here, ours and compiled, takes only pointers.
fn signature(module: &JITModule, pointers: usize, returns: Option<Type>) -> Signature {
    let pointer = AbiParam::new(module.target_config().pointer_type());
    let mut signature = module.make_signature();
    signature.params = vec![pointer; pointers];
    signature.returns.extend(returns.map(AbiParam::new));
    signature
}

fn to_string(error: impl std::fmt::Display) -> String {
    error.to_string()
}

struct FunctionCompiler<'a> {
    builder: FunctionBuilder<'a>,
    scalars: Value,
    results: Value,
    body: Value,
    pointer: Type,
    /// By `Helper`.
    helpers: Vec<FuncRef>,
    route: &'a Route,
    types: &'a [Dataclass],
    responses: &'a mut Vec<Response>,
}

/// A piece of a response body.
enum Part<'a> {
    Json(String),
    Value(&'a Expression),
}

impl<'a> FunctionCompiler<'a> {
    /// Returns whether every path through the block ends the handler.
    fn block(&mut self, code: &'a [Statement]) -> Result<bool, String> {
        let mut has_ended = false;
        for statement in code {
            if has_ended {
                return Err("there is code that never runs".to_string());
            }
            has_ended = match statement {
                Statement::If {
                    condition,
                    then,
                    otherwise,
                } => self.branch(condition, then, otherwise)?,
                Statement::Return(value) => {
                    self.return_value(value.as_ref())?;
                    true
                }
                Statement::Abort { status, message } => {
                    if !(400..600).contains(status) {
                        return Err(format!("abort with status {status}"));
                    }
                    self.respond(Response::error_message(*status, message));
                    true
                }
                Statement::Respond {
                    status,
                    headers,
                    body,
                } => {
                    let mut parts = Vec::new();
                    for value in body {
                        self.flatten(value, &mut parts)?;
                    }
                    self.write(*status, headers, parts)?;
                    true
                }
            };
        }
        Ok(has_ended)
    }

    fn branch(
        &mut self,
        condition: &Expression,
        then: &'a [Statement],
        otherwise: &'a [Statement],
    ) -> Result<bool, String> {
        let holds = self.condition(condition)?;
        let then_block = self.builder.create_block();
        let else_block = self.builder.create_block();
        let next_block = self.builder.create_block();
        self.builder
            .ins()
            .brif(holds, then_block, &[], else_block, &[]);

        let mut have_ended = true;
        for (block, code) in [(then_block, then), (else_block, otherwise)] {
            self.builder.switch_to_block(block);
            if !self.block(code)? {
                self.builder.ins().jump(next_block, &[]);
                have_ended = false;
            }
        }
        if !have_ended {
            self.builder.switch_to_block(next_block);
        }
        Ok(have_ended)
    }

    fn condition(&mut self, condition: &Expression) -> Result<Value, String> {
        match condition {
            Expression::Equal(sides) => {
                let sides = [self.scalar(&sides[0])?, self.scalar(&sides[1])?];
                Ok(self.call(Helper::Equal, &sides))
            }
            Expression::NotEqual(sides) => {
                let sides = [self.scalar(&sides[0])?, self.scalar(&sides[1])?];
                let equal = self.call(Helper::Equal, &sides);
                Ok(self.not(equal))
            }
            Expression::Not(condition) => {
                let holds = self.condition(condition)?;
                Ok(self.not(holds))
            }
            Expression::IsNone(value) => match **value {
                Expression::Query(index) => {
                    let result = self.result(index)?;
                    Ok(self.call(Helper::ResultIsNone, &[result]))
                }
                _ => {
                    let scalar = self.scalar(value)?;
                    Ok(self.call(Helper::ScalarIsNone, &[scalar]))
                }
            },
            _ => {
                let sides = [self.scalar(condition)?, self.constant(Scalar::Bool(true))];
                Ok(self.call(Helper::Equal, &sides))
            }
        }
    }

    fn not(&mut self, holds: Value) -> Value {
        self.builder.ins().icmp_imm_u(IntCC::Equal, holds, 0)
    }

    fn return_value(&mut self, value: Option<&'a Expression>) -> Result<(), String> {
        let (status, headers) = (self.route.status, &self.route.headers);
        let Some(value) = value else {
            self.respond(Response::new(status, headers, Some(""))?);
            return Ok(());
        };
        if matches!(status, 204 | 205 | 304) {
            return Err(format!("status {status} cannot have a body"));
        }

        let mut headers = headers.clone();
        let is_content_type = |name: &str| name.eq_ignore_ascii_case("content-type");
        if !headers.iter().any(|(name, _)| is_content_type(name)) {
            headers.push(("content-type".to_string(), "application/json".to_string()));
        }
        let mut parts = Vec::new();
        self.flatten(value, &mut parts)?;
        self.write(status, &headers, parts)
    }

    /// Splits a value into the JSON that is known now and the values that are not.
    fn flatten(&self, value: &'a Expression, parts: &mut Vec<Part<'a>>) -> Result<(), String> {
        match value {
            Expression::Json(text) => add_json(parts, text),
            Expression::Lit(literal) => {
                let mut text = Vec::new();
                literal.scalar().write_json(&mut text);
                add_json(parts, &String::from_utf8_lossy(&text));
            }
            Expression::New { dataclass, values } => {
                let dataclass = self
                    .types
                    .get(*dataclass)
                    .ok_or_else(|| format!("unknown type {dataclass}"))?;
                if values.len() != dataclass.fields.len() {
                    return Err(format!("wrong number of values for {}", dataclass.name));
                }
                for (index, ((name, _), value)) in dataclass.fields.iter().zip(values).enumerate() {
                    let mut key = if index == 0 { b"{" } else { b"," }.to_vec();
                    json::write_string(&mut key, name);
                    key.push(b':');
                    add_json(parts, &String::from_utf8_lossy(&key));
                    self.flatten(value, parts)?;
                }
                add_json(parts, if values.is_empty() { "{}" } else { "}" });
            }
            Expression::List(values) => {
                add_json(parts, "[");
                for (index, value) in values.iter().enumerate() {
                    if index > 0 {
                        add_json(parts, ",");
                    }
                    self.flatten(value, parts)?;
                }
                add_json(parts, "]");
            }
            _ => parts.push(Part::Value(value)),
        }
        Ok(())
    }

    fn write(&mut self, status: u16, headers: &Headers, parts: Vec<Part>) -> Result<(), String> {
        if let [] | [Part::Json(_)] = &parts[..] {
            let body = match parts.into_iter().next() {
                Some(Part::Json(text)) => text,
                _ => String::new(),
            };
            self.respond(Response::new(status, headers, Some(&body))?);
            return Ok(());
        }
        for part in parts {
            let (write, value) = match part {
                Part::Json(text) => {
                    let text: &'static str = text.leak();
                    (Helper::WriteLiteral, self.constant(text))
                }
                Part::Value(Expression::Query(index)) => {
                    (Helper::WriteResult, self.result(*index)?)
                }
                Part::Value(value) => (Helper::WriteScalar, self.scalar(value)?),
            };
            self.run(write, &[self.body, value]);
        }
        self.respond(Response::new(status, headers, None)?);
        Ok(())
    }

    /// Ends the handler.
    fn respond(&mut self, response: Response) {
        let index = self.responses.len() as i64;
        self.responses.push(response);
        let index = self.builder.ins().iconst(types::I32, index);
        self.builder.ins().return_(&[index]);
    }

    fn run(&mut self, helper: Helper, args: &[Value]) -> Inst {
        let function = self.helpers[helper as usize];
        self.builder.ins().call(function, args)
    }

    /// For a helper that returns a value.
    fn call(&mut self, helper: Helper, args: &[Value]) -> Value {
        let call = self.run(helper, args);
        self.builder.inst_results(call)[0]
    }

    // These return addresses, as the helpers take them.

    fn scalar(&mut self, value: &Expression) -> Result<Value, String> {
        match value {
            Expression::Input(index) if *index < self.route.inputs.len() => {
                Ok(self.element::<Scalar>(self.scalars, *index))
            }
            Expression::Input(index) => Err(format!("unknown input {index}")),
            Expression::Lit(literal) => {
                let literal: &'static Literal = Box::leak(Box::new(literal.clone()));
                Ok(self.constant(literal.scalar()))
            }
            Expression::Equal(_)
            | Expression::NotEqual(_)
            | Expression::Not(_)
            | Expression::IsNone(_) => {
                let holds = self.condition(value)?;
                let [yes, no] = [true, false].map(|value| self.constant(Scalar::Bool(value)));
                Ok(self.builder.ins().select(holds, yes, no))
            }
            _ => Err("unsupported value".to_string()),
        }
    }

    fn result(&mut self, index: usize) -> Result<Value, String> {
        if index >= self.route.queries.len() {
            return Err(format!("unknown query {index}"));
        }
        Ok(self.element::<Vec<u8>>(self.results, index))
    }

    fn element<T>(&mut self, array: Value, index: usize) -> Value {
        let offset = index * size_of::<T>();
        self.builder.ins().iadd_imm_u(array, offset as i64)
    }

    /// Leaked because the compiled code refers to it forever.
    fn constant<T: 'static>(&mut self, value: T) -> Value {
        let address = std::ptr::from_ref(Box::leak(Box::new(value))) as i64;
        self.builder.ins().iconst(self.pointer, address)
    }
}

fn add_json(parts: &mut Vec<Part>, text: &str) {
    match parts.last_mut() {
        Some(Part::Json(last)) => last.push_str(text),
        _ => parts.push(Part::Json(text.to_string())),
    }
}
