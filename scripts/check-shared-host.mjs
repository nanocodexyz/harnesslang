#!/usr/bin/env node
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { register } from "node:module";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const pin = "b99f5cc56955d501ccbf54234d68ff9dc17ad000";
mkdirSync(join(root, "output"), { recursive: true });
const out = mkdtempSync(join(root, "output/check-shared-"));
register("data:text/javascript," + encodeURIComponent('export async function load(url,context,next){if(!url.endsWith(".wasm"))return next(url,context);return {format:"module",shortCircuit:true,source:\'import {readFileSync} from "node:fs";export default new WebAssembly.Module(readFileSync(new URL(\'+JSON.stringify(url)+\')));\'};}'), import.meta.url);
const extra = "\nexport const checked = { smallNumber, u64, linesOf, resumeFrom, pointOf, dispatchConcurrently, isObject };\n";
const platforms = ["cloudflare", "vercel"];
const original = Object.fromEntries(platforms.map((name) => [name, execFileSync("git", ["show", `${pin}:hosts/${name}.mjs`], { cwd: root, encoding: "utf8" })]));
const current = Object.fromEntries(platforms.map((name) => [name, readFileSync(join(root, "hosts", `${name}.mjs`), "utf8")]));
const shared = readFileSync(join(root, "hosts/shared.mjs"), "utf8");
async function modules(name, sources, common) {
  const dir = join(out, name);
  mkdirSync(dir);
  writeFileSync(join(dir, "program.wasm"), Uint8Array.of(0, 97, 115, 109, 1, 0, 0, 0));
  writeFileSync(join(dir, "program.mjs"), 'export default "AGFzbQEAAAA=";\n');
  if (common !== null) writeFileSync(join(dir, "shared.mjs"), common);
  return Promise.all(platforms.map(async (target) => {
    const path = join(dir, `${target}.mjs`);
    writeFileSync(path, sources[target] + extra);
    return import(pathToFileURL(path).href);
  }));
}
async function corpus(module, reference) {
  const rt = module.harness.runtime, h = module.checked, results = [];
  async function check(name, run, expected) {
    let result;
    try { result = { ok: await run() }; } catch (error) { result = { error: error.constructor.name, message: error.message }; }
    try {
      if (arguments.length === 3) assert.deepEqual(result, expected, name);
      if (reference !== undefined) assert.deepEqual(result, reference[results.length][1], name);
    } catch (error) { error.fixture = name; throw error; }
    results.push([name, result]);
  }
  const json = (text) => rt.encodeJson(rt.decodeJson(text));
  for (const [text, expected] of [
    ['{"z":1,"a":2,"z":3}', '{"a":2,"z":3}'], ['{"2":2,"10":10,"a":0}', '{"10":10,"2":2,"a":0}'],
    ['[9007199254740993,18446744073709551615,-0,1.25,1e3]', '[9007199254740993,18446744073709551615,0,1.25,1000]'],
    ['{"astral":"😀","combining":"é","lone":"\\ud800","control":"\\n\\u0000"}', '{"astral":"😀","combining":"é","control":"\\n\\u0000","lone":"\\ud800"}'],
  ]) await check(`json:${text}`, () => json(text), { ok: expected });
  for (const characters of [29999, 30000, 30001, 262144, 1048576]) {
    const text = "界".repeat(characters - 1) + "😀", literal = JSON.stringify(text);
    await check(`json:unicode-scalars:${characters}`, () => json(literal) === literal && rt.decodeJson(rt.encodeJson(text)) === text, { ok: true });
  }
  await check("json:ansi-controls", () => json(JSON.stringify("\u001b[31mred\u001b[0m\u0000\b\f\r\n\t\\\"")), { ok: JSON.stringify("\u001b[31mred\u001b[0m\u0000\b\f\r\n\t\\\"") });
  for (const text of ["{", "[1,]", '{"a":01}', '"\\uZZZZ"', "null true", "undefined"]) {
    await check(`invalid-json:${text}`, () => { try { rt.decodeJson(text); } catch (error) { return error instanceof rt.DecodeError; } return false; }, { ok: true });
  }
  for (const value of [null, [], {}, "x", 0n]) await check(`object:${String(value)}`, () => h.isObject(value), { ok: value !== null && typeof value === "object" && !Array.isArray(value) });
  for (const value of [0n, 9007199254740991n, -1n, 9007199254740992n, 1, "1"]) await check(`small:${String(value)}:${typeof value}`, () => h.smallNumber(value, "turn"));
  for (const value of [0n, 18446744073709551615n, -1n, 18446744073709551616n, "17", "x"]) await check(`u64:${value}`, () => h.u64(value, "word"));
  for (const text of ["a\nb\n", "\n", "", "a"]) await check(`lines:${text}`, () => h.linesOf(text));
  for (const value of [{ key: "κ", answer: "😀" }, { key: "x" }, [], null, { key: 1n, answer: "" }]) await check("resume", () => h.resumeFrom(value));
  await check("finish", () => rt.finishJson({ turn: 7, outcome: "done", result: "😀" }), { ok: { turn: 7n, outcome: "done", result: "😀" } });
  for (let point = 0; point < 13; point++) await check(`point:${point}`, () => h.pointOf(point, 2, 2));
  await check("point:invalid", () => h.pointOf(13, 0, 0));
  const env = { SET: "secret", EMPTY: "" }, requests = [];
  const fetch = async (url, init) => { requests.push([url, init]); return { ok: true, status: 201, headers: [["x-test", "v"]], text: async () => '{"ok":true}' }; };
  const valid = { method: "POST", url: "https://${SET}/x/${EMPTY:-fallback}", headers: [["x-key", "${SET}"], ["x-key", "twice"]], body: "${SET}" };
  const host = rt.defaultHost({ fetch, env, now: () => 20, random: () => 17n, toolsUrl: "tools", listingsUrl: "listings", modelUrl: "model" });
  await check("wire:valid", () => host.model(JSON.stringify({ http: valid })), { ok: '{"body":"{\\"ok\\":true}","headers":[["x-test","v"]],"status":201}' });
  await check("wire:request", () => requests.pop(), { ok: ["https://secret/x/fallback", { method: "POST", headers: [["x-key", "secret"], ["x-key", "twice"]], body: "${SET}" }] });
  for (const change of [{ headers: null }, { headers: [["x"]] }, { headers: [[3, "x"]] }, { url: 1 }, { method: false }, { body: {} }, { url: "${MISSING}" }, { url: "${EMPTY}" }, { url: "${BAD-NAME}" }, { url: "${SET" }]) {
    await check(`wire:invalid:${JSON.stringify(change)}`, () => host.model(JSON.stringify({ http: { ...valid, ...change } })));
  }
  assert.equal(requests.length, 0, "invalid wire requests must not fetch");
  for (const text of ["{}", "[]", "null", '{"http":null}']) await check(`model:${text}`, () => host.model(text));
  for (const name of ["tool", "listing", "recover", "jobs", "cell"]) await check(`default:${name}`, () => host[name]("{}"));
  for (const name of ["now", "clock", "random"]) await check(`default:${name}`, () => host[name]());
  await check("sleep:past", () => host.sleep(0, 0, 10n), { ok: 20n });
  await check("hold:past", () => host.hold(0, 0, 10n), { ok: 20n });
  for (const panic of [false, true]) await check(`wire:throw:${panic}`, () => rt.wireCall(async () => { throw panic ? new rt.Panic("sentinel") : new Error("network"); }, () => "v", valid));
  await check("wire:body-read-error", () => rt.wireCall(async () => ({ text: async () => { throw new Error("read"); } }), () => "v", valid), { ok: { transport: "read" } });
  const bad = rt.defaultHost({ fetch: async () => ({ ok: false, status: 503, text: async () => "busy" }), toolsUrl: "tools" });
  await check("post:status", () => bad.tool("{}"));
  const invalid = rt.defaultHost({ fetch: async () => ({ ok: true, text: async () => "{" }), toolsUrl: "tools" });
  await check("post:json", () => invalid.tool("{}"));
  for (const limit of [1, 2, null]) await check(`dispatch:${limit}`, async () => {
    const hooks = [], items = [0, 1, 2].map((id) => ({ id, effect: "external" }));
    const value = await h.dispatchConcurrently({ hook: async (point) => { hooks.push(point); }, tool: async ({ id }) => { if (id === 0) await new Promise(setImmediate); return `out${id}`; } }, items, limit);
    assert.deepEqual(value.map(([id]) => id), limit === 1 ? [0, 1, 2] : [1, 2, 0]);
    assert.equal(hooks.filter((point) => point.point === "before_run" && point.effect === "external").length, 3);
    assert.equal(hooks.filter((point) => point.point === "after_run").length, 3);
    return { value, hooks };
  });
  await check("dispatch:empty", () => h.dispatchConcurrently({}, [], null));
  return results;
}
const baseline = await modules("baseline", original, null), candidate = await modules("candidate", current, shared);
const expected = await Promise.all(baseline.map((module) => corpus(module)));
for (let index = 0; index < platforms.length; index++) assert.deepEqual(await corpus(candidate[index], expected[index]), expected[index], platforms[index]);
const plants = [
  ["integer-precision", 'typeof value === "number" && context !== undefined', 'false && context !== undefined', "json:"],
  ["key-order", 'Object.keys(value).sort()', 'Object.keys(value)', "json:"],
  ["wire-default", 'inner.slice(mark + WIRE_DEFAULT_MARK.length)', '""', "wire:request"],
  ["header-validation", 'pair.length !== 2', 'pair.length !== 1', "wire:valid"],
  ["panic-swallowed", 'if (error instanceof Panic) throw error;', 'if (false) throw error;', "wire:throw:true"],
  ["dispatch-hook", 'await world.hook({ point: "after_run", kind: "dispatch", effect: requests[index].effect });', '', "dispatch:1"],
];
const caughtCases = [];
for (const [name, anchor, change, fixture] of plants) {
  assert.equal(shared.split(anchor).length, 2, `unique mutant anchor: ${name}`);
  const loaded = await modules(`mutant-${name}`, current, shared.replace(anchor, () => change));
  for (let index = 0; index < platforms.length; index++) {
    let caught = false;
    try { assert.deepEqual(await corpus(loaded[index], expected[index]), expected[index]); } catch (error) { if (!(error instanceof assert.AssertionError)) throw error; assert(error.fixture?.startsWith(fixture), `wrong mutant failure: ${name}: ${error.fixture}`); caughtCases.push({ name, platform: platforms[index], fixture: error.fixture }); caught = true; }
    assert(caught, `mutant survived: ${name}/${platforms[index]}`);
  }
}
writeFileSync(join(out, "evidence.json"), JSON.stringify({ baseline: pin, platformCases: expected.map((cases) => cases.length), caughtCases }, null, 2) + "\n");
console.log(`shared-host parity: ${expected[0].length + expected[1].length} platform-cases; ${plants.length * platforms.length} mutant-platform pairs caught; baseline=${pin}; evidence=${out}`);
