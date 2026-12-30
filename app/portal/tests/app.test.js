// 実行: node --test app/portal/tests/*.test.js
const test = require("node:test");
const assert = require("node:assert/strict");
const { backupWarning, fetchLastSuccess } = require("../app.js");

const HOUR = 3600;
const last = new Date(2026, 11, 28, 3, 5).getTime() / 1000;

test("shows nothing while the last backup is within 26 hours", () => {
  assert.equal(backupWarning(last, last), "");
  assert.equal(backupWarning(last, last + 26 * HOUR), "");
});

test("warns with the last success time after 26 hours", () => {
  assert.equal(
    backupWarning(last, last + 26 * HOUR + 1),
    "バックアップが止まっています（最後の成功：2026/12/28 03:05）。管理者に知らせてください。",
  );
});

test("warns when there is no valid record", () => {
  for (const value of [null, undefined, "abc", Number.NaN, 0]) {
    assert.match(backupWarning(value, last), /成功した記録がありません/);
  }
});

const respond = (status, json) => async () => ({ status, ok: status === 200, json });

test("reads the last success time", async () => {
  assert.equal(await fetchLastSuccess(respond(200, async () => ({ last_success: last }))), last);
});

test("treats a missing or broken file as no record", async () => {
  assert.equal(await fetchLastSuccess(respond(404)), null);
  const broken = async () => {
    throw new SyntaxError("broken");
  };
  assert.equal(await fetchLastSuccess(respond(200, broken)), null);
});

test("does not treat a server error as a missing record", async () => {
  await assert.rejects(fetchLastSuccess(respond(502)), /HTTP 502/);
});
