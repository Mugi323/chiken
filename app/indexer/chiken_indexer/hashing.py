"""差分更新判定用のcontent_hash計算（design書5.1節）。"""

import hashlib
import json

# 索引の作り方の版。チャンク分割やEmbeddingに渡す文章など、同じ文書から作られる索引の中身が
# 変わる修正をしたら1つ上げる（次のサイクルで全文書が索引化し直される）。
# 2: タイトルを付けてEmbeddingする
INDEX_FORMAT_VERSION = 2


def content_hash(title: str, url: str, text: str, chunk_size: int, chunk_overlap: int) -> str:
    """索引に保存する内容（タイトル・URL・本文）と、索引の作り方のハッシュ。

    本文だけで判定すると、タイトルだけの変更が検索結果に反映されない（Issue #109）。
    作り方も含めないと、チャンクの設定を変えても既存の文書が古い設定のまま残る。
    """
    # 単純に連結すると項目の境目が曖昧になるため、JSON配列にしてからハッシュする。
    payload = json.dumps(
        [INDEX_FORMAT_VERSION, chunk_size, chunk_overlap, title, url, text], ensure_ascii=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
