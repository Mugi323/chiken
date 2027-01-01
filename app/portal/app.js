(() => {
  "use strict";

  // backup.sh が結果の日時を書き出すファイル（Issue #137）。
  const STATUS_URL = "backup-status.json";
  // 毎日1回の実行に、所要時間などの余裕を足した時間。
  const STALE_AFTER_SECONDS = 26 * 60 * 60;

  // 最後に成功・失敗した日時（UNIX秒）から警告文を作る。問題がなければ空文字を返す。
  // last_failure は、最後の実行が失敗したときだけ入っている。
  function backupWarning(status, nowSeconds) {
    const lastSuccess = status?.last_success;
    if (!Number.isFinite(lastSuccess) || lastSuccess <= 0) {
      return "バックアップが成功した記録がありません。管理者に知らせてください。";
    }
    const stale = nowSeconds - lastSuccess > STALE_AFTER_SECONDS;
    if (!stale && !status.last_failure) return "";
    const date = new Date(lastSuccess * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    const time = `${date.getFullYear()}/${date.getMonth() + 1}/${date.getDate()} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
    const problem = stale ? "バックアップが止まっています" : "バックアップに失敗しました";
    return `${problem}（最後の成功：${time}）。管理者に知らせてください。`;
  }

  // 記録がない・壊れているときは null（警告する）、サーバの一時的なエラーは例外（警告しない）にする。
  async function fetchStatus(fetchFn) {
    const response = await fetchFn(STATUS_URL, { cache: "no-store" });
    if (response.status === 404) return null;
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  async function init() {
    try {
      const message = backupWarning(await fetchStatus(fetch), Date.now() / 1000);
      if (!message) return;
      const element = document.getElementById("backup-warning");
      element.textContent = message;
      element.hidden = false;
    } catch (error) {
      console.error("バックアップの状態を取得できませんでした", error);
    }
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { backupWarning, fetchStatus };
  } else {
    init();
  }
})();
