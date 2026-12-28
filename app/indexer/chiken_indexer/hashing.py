"""差分更新判定用のcontent_hash計算（design書5.1節）。"""

import hashlib
import json


def content_hash(title: str, url: str, text: str) -> str:
    """索引に保存する内容（タイトル・URL・本文）のハッシュ。

    本文だけで判定すると、タイトルだけの変更が検索結果に反映されない（Issue #109）。
    """
    # 単純に連結すると項目の境目が曖昧になるため、JSON配列にしてからハッシュする。
    payload = json.dumps([title, url, text], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
