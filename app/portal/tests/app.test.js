// 実行: node --test app/portal/tests/*.test.js
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { backupWarning, fetchStatus } = require("../app.js");

const HOUR = 3600;
const last = new Date(2026, 11, 28, 3, 5).getTime() / 1000;
const ok = { last_success: last };

test("shows nothing while the last backup is within 26 hours", () => {
  assert.equal(backupWarning(ok, last), "");
  assert.equal(backupWarning(ok, last + 26 * HOUR), "");
});

test("warns with the last success time after 26 hours", () => {
  assert.equal(
    backupWarning(ok, last + 26 * HOUR + 1),
    "バックアップが止まっています（最後の成功：2026/12/28 03:05）。管理者に知らせてください。",
  );
});

test("warns right after a failure, without waiting 26 hours", () => {
  assert.equal(
    backupWarning({ ...ok, last_failure: last + HOUR }, last + HOUR),
    "バックアップに失敗しました（最後の成功：2026/12/28 03:05）。管理者に知らせてください。",
  );
});

test("warns when there is no valid record", () => {
  for (const value of [null, undefined, "abc", Number.NaN, 0]) {
    assert.match(backupWarning({ last_success: value }, last), /成功した記録がありません/);
  }
  assert.match(backupWarning(null, last), /成功した記録がありません/);
  assert.match(backupWarning({ last_success: null, last_failure: last }, last), /成功した記録がありません/);
});

test("never shows text taken from the status file", () => {
  const leaked = "/srv/secret";
  assert.doesNotMatch(backupWarning({ last_success: leaked, last_failure: leaked }, last), /secret/);
  assert.doesNotMatch(backupWarning({ ...ok, last_failure: leaked, path: leaked }, last), /secret/);
});

const respond = (status, json) => async () => ({ status, ok: status === 200, json });

test("reads the status", async () => {
  assert.deepEqual(await fetchStatus(respond(200, async () => ok)), ok);
});

test("treats a missing or broken file as no record", async () => {
  assert.equal(await fetchStatus(respond(404)), null);
  const broken = async () => {
    throw new SyntaxError("broken");
  };
  assert.equal(await fetchStatus(respond(200, broken)), null);
});

test("does not treat a server error as a missing record", async () => {
  await assert.rejects(fetchStatus(respond(502)), /HTTP 502/);
});

test("opens only Outline in a new tab, and says so in the link text", () => {
  const html = fs.readFileSync(path.join(__dirname, "../index.html"), "utf8");
  const cards = html.match(/<a class="card"[\s\S]*?<\/a>/g);
  assert.equal(cards.length, 3);
  const [outline, ...others] = cards;
  assert.match(outline, /^<a class="card" href="https:\/\/knowledge\.lab\.local\/" target="_blank" rel="noopener">/);
  assert.match(outline, /<span class="card-note">新しいタブで開きます<\/span>/);
  for (const card of others) assert.doesNotMatch(card, /target=|新しいタブ/);
});
