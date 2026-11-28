const EPOCH = 0n;
const LINE_END = "\n";
const WORD_BITS = 32n;
const LOW_WORD = 0xffffffffn;
const U64_MAX = 0xffffffffffffffffn;
const POINTS = ["before_flush", "after_flush", "before_run", "after_run", "before_acknowledge", "cell_before_header", "cell_after_header", "cell_entry", "cell_before_nested", "cell_after_nested", "cell_waiting", "cell_before_finished", "cell_after_finished"];
const RUN_POINTS = ["before_run", "after_run"];
const NESTED_POINTS = ["cell_before_nested", "cell_after_nested"];
const KINDS = ["tool", "dispatch", "model", "now", "random", "listing", "cell", "wait", "hold", "suspend", "deny"];
const EFFECTS = ["none", "idempotent", "external"];
const WIRE_OPEN = "${";
const WIRE_DEFAULT_MARK = ":-";

class Panic extends Error {}
class Corrupt extends Error {}
class DecodeError extends Error {}
class HostError extends Error {}
class ModuleFailure extends Error {}

function assert(condition, message) {
  if (!condition) throw new Panic("assertion failed: " + message);
}

function decodeJson(text) {
  try {
    return JSON.parse(text, (key, value, context) => (typeof value === "number" && context !== undefined && /^-?[0-9]+$/.test(context.source) ? BigInt(context.source) : value));
  } catch (error) {
    if (error instanceof SyntaxError) throw new DecodeError(error.message);
    throw error;
  }
}

function encodeJson(value) {
  if (typeof value === "bigint") return value.toString();
  if (Array.isArray(value)) return "[" + value.map(encodeJson).join(",") + "]";
  if (value !== null && typeof value === "object") {
    return "{" + Object.keys(value).sort().map((key) => JSON.stringify(key) + ":" + encodeJson(value[key])).join(",") + "}";
  }
  return JSON.stringify(value);
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function smallNumber(value, what) {
  if (typeof value !== "bigint" || value < 0n || value > BigInt(Number.MAX_SAFE_INTEGER)) throw new DecodeError(what + " is not a number");
  return Number(value);
}

function u64(value, what) {
  const number = BigInt(value);
  assert(number >= 0n && number <= U64_MAX, what + " is a u64");
  return number;
}

function linesOf(text) {
  assert(text.endsWith(LINE_END), "a flush ends at a line end");
  return text.slice(0, -LINE_END.length).split(LINE_END);
}

function resumeFrom(json) {
  if (!isObject(json) || typeof json.key !== "string" || typeof json.answer !== "string") throw new DecodeError("a resume carries a text key and a text answer");
  return { key: json.key, answer: json.answer };
}

function finishJson(finish) {
  return { outcome: finish.outcome, result: finish.result, turn: BigInt(finish.turn) };
}

function pointOf(point, kind, effect) {
  const name = POINTS[point];
  assert(name !== undefined, "a hook names a point");
  if (NESTED_POINTS.includes(name)) return { point: name, effect: EFFECTS[effect] };
  if (!RUN_POINTS.includes(name)) return { point: name };
  return { point: name, kind: KINDS[kind], effect: EFFECTS[effect] };
}

function wireExpand(text, lookup) {
  let out = "";
  let rest = text;
  for (let start = rest.indexOf(WIRE_OPEN); start >= 0; start = rest.indexOf(WIRE_OPEN)) {
    out += rest.slice(0, start);
    const after = rest.slice(start + WIRE_OPEN.length);
    const end = after.indexOf("}");
    if (end < 0) throw new HostError("an unclosed " + WIRE_OPEN + " in " + JSON.stringify(text));
    const inner = after.slice(0, end);
    const mark = inner.indexOf(WIRE_DEFAULT_MARK);
    const name = mark < 0 ? inner : inner.slice(0, mark);
    if (!/^[A-Za-z0-9_]+$/.test(name)) throw new HostError(WIRE_OPEN + inner + "} does not name an environment variable");
    const value = lookup(name);
    if (typeof value === "string" && value !== "") out += value;
    else if (mark >= 0) out += inner.slice(mark + WIRE_DEFAULT_MARK.length);
    else throw new HostError("the environment has no " + name);
    rest = after.slice(end + 1);
  }
  return out + rest;
}

function wireText(value, what) {
  if (typeof value !== "string") throw new HostError(what + " is not text: " + encodeJson(value ?? null));
  return value;
}

async function wireCall(fetcher, lookup, http) {
  let response;
  let body;
  try {
    const listed = http.headers;
    if (!Array.isArray(listed)) throw new HostError("a wire request's headers are not a list: " + encodeJson(listed ?? null));
    const headers = listed.map((pair) => {
      if (!Array.isArray(pair) || pair.length !== 2) throw new HostError("a header is not a [name, value] pair: " + encodeJson(pair));
      return [wireExpand(wireText(pair[0], "a header's name"), lookup), wireExpand(wireText(pair[1], "a header's value"), lookup)];
    });
    const url = wireExpand(wireText(http.url, "a wire request's url"), lookup);
    const init = { method: wireText(http.method, "a wire request's method"), headers, body: wireText(http.body, "a wire request's body") };
    response = await fetcher(url, init);
    body = await response.text();
  } catch (error) {
    if (error instanceof Panic) throw error;
    return { transport: String(error?.message ?? error) };
  }
  return { body, headers: [...response.headers], status: BigInt(response.status) };
}

function defaultHost(config) {
  const post = async (url, text, signal) => {
    const response = await config.fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: text, signal });
    const body = await response.text();
    if (!response.ok) throw new HostError(url + " answered " + response.status + ": " + body);
    decodeJson(body);
    return body;
  };
  return {
    tool(text) {
      return post(config.toolsUrl, text);
    },
    listing(text) {
      return post(config.listingsUrl, text);
    },
    async model(text) {
      const request = decodeJson(text);
      if (!isObject(request) || request.http === undefined) return post(config.modelUrl, text);
      return encodeJson(await wireCall(config.fetch, (name) => config.env?.[name], request.http));
    },
    recover(text) {
      return config.recoverUrl === undefined ? '"unknown"' : post(config.recoverUrl, text);
    },
    jobs(text) {
      return config.jobsUrl === undefined ? "[]" : post(config.jobsUrl, text);
    },
    cell(text) {
      if (config.cellsUrl === undefined) throw new Panic("this module runs code cells, and HL_CELLS_URL names no cell engine");
      return post(config.cellsUrl, text);
    },
    wait(cell, timer, untilMs) {
      return this.sleep(0, 0, untilMs);
    },
    now() {
      return BigInt(config.now());
    },
    clock() {
      return BigInt(config.now());
    },
    async sleep(turn, seq, untilMs) {
      const left = Number(untilMs) - Number(config.now());
      if (left > 0) await new Promise((resolve) => setTimeout(resolve, left));
      const clock = BigInt(config.now());
      return clock > untilMs ? clock : untilMs;
    },
    hold(turn, seq, untilMs) {
      return this.sleep(turn, seq, untilMs);
    },
    random() {
      return u64(config.random(), "random");
    },
  };
}

function platformRandom() {
  return crypto.getRandomValues(new BigUint64Array(1))[0];
}

async function dispatchConcurrently(world, requests, limit) {
  const completed = [];
  let next = 0;
  const worker = async () => {
    for (let taken = 0; taken < requests.length; taken++) {
      const index = next;
      if (index >= requests.length) return;
      next += 1;
      await world.hook({ point: "before_run", kind: "dispatch", effect: requests[index].effect });
      const output = await world.tool(requests[index]);
      await world.hook({ point: "after_run", kind: "dispatch", effect: requests[index].effect });
      completed.push([index, output]);
    }
  };
  const width = limit === null ? requests.length : Math.min(limit, requests.length);
  assert(width > 0, "a batch runs at least one request");
  const workers = [];
  for (let slot = 0; slot < width; slot++) workers.push(worker());
  await Promise.all(workers);
  return completed;
}

export {
  EPOCH, LINE_END, WORD_BITS, LOW_WORD, Panic, Corrupt, DecodeError, HostError, ModuleFailure, assert,
  decodeJson, encodeJson, isObject, smallNumber, u64, linesOf, resumeFrom, finishJson, pointOf, wireCall,
  defaultHost, platformRandom, dispatchConcurrently,
};
