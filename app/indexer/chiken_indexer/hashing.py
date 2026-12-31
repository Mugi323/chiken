"""差分更新判定用のcontent_hash計算（design書5.1節）。"""

import hashlib
import json

# 索引の作り方の版。同じ文書から作られる索引の中身が変わる修正をしたら1つ上げる
# （次のサイクルで全文書が索引化し直される）。
# 2: Keyword検索用に正規化した本文（text_normalized）を持たせる（Issue #119）
# 3: タイトルをEmbeddingと text_normalized に含める（Issue #118）
# 4: 行の途中で切れないように分割する（Issue #140）
INDEX_FORMAT_VERSION = 4


def content_hash(title: str, url: str, text: str) -> str:
    """索引に保存する内容（タイトル・URL・本文）と、索引の作り方の版のハッシュ。

    本文だけで判定すると、タイトルだけの変更が検索結果に反映されない（Issue #109）。
    """
    # 単純に連結すると項目の境目が曖昧になるため、JSON配列にしてからハッシュする。
    payload = json.dumps([INDEX_FORMAT_VERSION, title, url, text], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
