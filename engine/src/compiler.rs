use cranelift::codegen::ir::FuncRef;
use cranelift::prelude::*;
use cranelift_jit::{JITBuilder, JITModule};
use cranelift_module::{FuncId, Linkage, Module, default_libcall_names};

use crate::inputs::{MAX_PARAMS, Scalars};
use crate::ir::{Condition, Mode, Nullable, Operand, Operator, Part, Query, Statement};
use crate::response::Response;
use crate::scalar::Scalar;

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

// For a value that is the whole body, where Python's `data or {}` applies.
extern "C" fn write_scalar_or_empty(body: &mut Vec<u8>, scalar: &Scalar) {
    if scalar.is_falsy() {
        body.extend_from_slice(b"{}");
    } else {
        scalar.write_json(body);
    }
}

extern "C" fn write_result_or_empty(body: &mut Vec<u8>, result: &Vec<u8>) {
    let is_empty = matches!(&result[..], b"null" | b"[]");
    body.extend_from_slice(if is_empty { b"{}" } else { result });
}

/// The functions above, as machine code refers to them.
#[derive(Clone, Copy, Debug)]
enum Helper {
    Equal,
    WriteLiteral,
    WriteScalar,
    WriteScalarOrEmpty,
    ScalarIsNone,
    WriteResult,
    WriteResultOrEmpty,
    ResultIsNone,
}

impl Helper {
    const ALL: [Helper; 8] = [
        Helper::Equal,
        Helper::WriteLiteral,
        Helper::WriteScalar,
        Helper::WriteScalarOrEmpty,
        Helper::ScalarIsNone,
        Helper::WriteResult,
        Helper::WriteResultOrEmpty,
        Helper::ResultIsNone,
    ];

    /// The address, the number of arguments and the type returned.
    fn describe(self) -> (*const u8, usize, Option<Type>) {
        match self {
            Helper::Equal => (equal as *const u8, 2, Some(types::I8)),
            Helper::WriteLiteral => (write_literal as *const u8, 2, None),
            Helper::WriteScalar => (write_scalar as *const u8, 2, None),
            Helper::WriteScalarOrEmpty => (write_scalar_or_empty as *const u8, 2, None),
            Helper::ScalarIsNone => (scalar_is_none as *const u8, 1, Some(types::I8)),
            Helper::WriteResult => (write_result as *const u8, 2, None),
            Helper::WriteResultOrEmpty => (write_result_or_empty as *const u8, 2, None),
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

    pub fn add(
        &mut self,
        code: &[Statement],
        param_names: &[&str],
        input_count: usize,
        queries: &[Query],
    ) -> Result<(), String> {
        if queries.len() > MAX_QUERIES {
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
            param_names,
            input_count,
            queries,
            responses: &mut self.responses,
        };
        if !function.block(code)? {
            return Err("the code must end in a return".to_string());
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
    param_names: &'a [&'a str],
    input_count: usize,
    queries: &'a [Query],
    responses: &'a mut Vec<Response>,
}

impl FunctionCompiler<'_> {
    /// Returns whether the block always returns.
    fn block(&mut self, code: &[Statement]) -> Result<bool, String> {
        for (index, statement) in code.iter().enumerate() {
            match statement {
                Statement::If { condition, then } => self.branch(condition, then)?,
                Statement::Return {
                    status,
                    headers,
                    body,
                } => {
                    if index + 1 < code.len() {
                        return Err("there is code after a return".to_string());
                    }
                    self.respond(*status, headers, body)?;
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    fn branch(&mut self, condition: &Condition, then: &[Statement]) -> Result<(), String> {
        let (holds, negate) = match condition {
            Condition::Compare { left, op, right } => {
                let args = [self.operand(left)?, self.operand(right)?];
                let equal = self.call(Helper::Equal, &args);
                (equal, *op == Operator::NotEqual)
            }
            Condition::IsNone { is_none, negate } => {
                if let Nullable::Query(index) = is_none
                    && self
                        .queries
                        .get(*index)
                        .is_some_and(|q| q.mode == Mode::All)
                {
                    return Err(format!("query {index} is a list and never None"));
                }
                let (is_none, value) = match is_none {
                    Nullable::Input(index) => (Helper::ScalarIsNone, self.input(*index)?),
                    Nullable::Query(index) => (Helper::ResultIsNone, self.result(*index)?),
                };
                (self.call(is_none, &[value]), *negate)
            }
        };
        let holds = holds.expect("conditions return a value");

        let then_block = self.builder.create_block();
        let next_block = self.builder.create_block();
        let (if_true, if_false) = if negate {
            (next_block, then_block)
        } else {
            (then_block, next_block)
        };
        self.builder.ins().brif(holds, if_true, &[], if_false, &[]);

        self.builder.switch_to_block(then_block);
        if !self.block(then)? {
            self.builder.ins().jump(next_block, &[]);
        }
        self.builder.switch_to_block(next_block);
        Ok(())
    }

    fn respond(
        &mut self,
        status: u16,
        headers: &[(String, String)],
        body: &[Part],
    ) -> Result<(), String> {
        let constant: Option<String> = body
            .iter()
            .map(|part| match part {
                Part::Lit(text) => Some(text.as_str()),
                _ => None,
            })
            .collect();
        let response = Response::new(status, headers, constant.as_deref())?;

        for part in body {
            let is_whole_body = body.len() == 1;
            let (write, value) = match part {
                Part::Lit(text) => {
                    let text: &'static str = text.clone().leak();
                    (Helper::WriteLiteral, self.constant(text))
                }
                Part::Param(name) => (Helper::WriteScalar, self.param(name)?),
                Part::Input(index) if is_whole_body => {
                    (Helper::WriteScalarOrEmpty, self.input(*index)?)
                }
                Part::Input(index) => (Helper::WriteScalar, self.input(*index)?),
                Part::Query(index) if is_whole_body => {
                    (Helper::WriteResultOrEmpty, self.result(*index)?)
                }
                Part::Query(index) => (Helper::WriteResult, self.result(*index)?),
            };
            if response.body.is_none() {
                self.call(write, &[self.body, value]);
            }
        }

        let index = self.responses.len() as i64;
        self.responses.push(response);
        let index = self.builder.ins().iconst(types::I32, index);
        self.builder.ins().return_(&[index]);
        Ok(())
    }

    fn call(&mut self, helper: Helper, args: &[Value]) -> Option<Value> {
        let call = self.builder.ins().call(self.helpers[helper as usize], args);
        self.builder.inst_results(call).first().copied()
    }

    // These return addresses, as the helpers take them.

    fn operand(&mut self, operand: &Operand) -> Result<Value, String> {
        match operand {
            Operand::Param(name) => self.param(name),
            Operand::Input(index) => self.input(*index),
            Operand::Lit(literal) => Ok(self.constant(match literal.scalar() {
                Scalar::Text(text) => Scalar::Text(text.to_string().leak()),
                Scalar::Int(value) => Scalar::Int(value),
                Scalar::Bool(value) => Scalar::Bool(value),
                Scalar::Null => Scalar::Null,
            })),
        }
    }

    fn param(&mut self, name: &str) -> Result<Value, String> {
        let index = self
            .param_names
            .iter()
            .position(|known| *known == name)
            .ok_or_else(|| format!("unknown param {name:?}"))?;
        Ok(self.element::<Scalar>(self.scalars, index))
    }

    fn input(&mut self, index: usize) -> Result<Value, String> {
        if index >= self.input_count {
            return Err(format!("unknown input {index}"));
        }
        Ok(self.element::<Scalar>(self.scalars, MAX_PARAMS + index))
    }

    fn result(&mut self, index: usize) -> Result<Value, String> {
        if index >= self.queries.len() {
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
