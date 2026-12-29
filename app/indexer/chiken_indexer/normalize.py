"""Keyword検索用の文字の正規化。

chiken-api（app/api/chiken_api/search.py の normalize_text）と同じ処理にそろえる。
片方だけ変えると、質問の語と索引の本文が一致しなくなる。
"""

import unicodedata


def normalize_text(text: str) -> str:
    """全角英数字・半角カタカナなどの違いと、英字の大文字小文字をそろえる。"""
    return unicodedata.normalize("NFKC", text).lower()
