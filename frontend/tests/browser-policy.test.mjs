import {test} from "node:test";
import assert from "node:assert/strict";
import {browserInputLimit, needsServerForEntireSource} from "../js/generated/browser-policy.js";

const MiB=1024*1024;
test("larger files use automatic AVC only on capable devices",()=>{
  assert.equal(browserInputLimit("auto",8,8),250*MiB);
  assert.equal(browserInputLimit("auto",4,4),250*MiB);
  assert.equal(browserInputLimit("auto",2,8),100*MiB);
  assert.equal(browserInputLimit("auto",8,2),100*MiB);
  assert.equal(browserInputLimit("auto",undefined,16),100*MiB);
  assert.equal(browserInputLimit("av1",16,16),100*MiB);
  assert.equal(browserInputLimit("server",16,16),100*MiB);
});
test("only source-wide incompatibilities skip remaining local attempts",()=>{
  assert.equal(needsServerForEntireSource("This video needs server processing."),true);
  assert.equal(needsServerForEntireSource("WebCodecs is unavailable."),true);
  assert.equal(needsServerForEntireSource("This output exceeds the browser size limit."),false);
  assert.equal(needsServerForEntireSource("Browser conversion took too long."),false);
});
