# 検索評価ツール（Recall@k / MRR）の使い方（Issue #38）

`app/eval/` に追加した評価ツール。chiken-api（Issue #34）へ質問を投げ、正解として
指定したOutline文書URLが検索結果の何位に現れたかからRecall@k・MRRを計測する。

design書11章の方針どおり、評価は「LLMの文章の上手さ」ではなく「必要な根拠文書を
取得できたか」で行う。

## 実際の質問セットはまだ存在しない

**本Issueの時点で、研究室の実文書がOutlineに投入されておらず、意味のある20〜50問の
質問セットを作れる状態ではない。** そのため本Issueで用意したのは評価の「ツールと形式」
のみであり、実際の質問セット作成は研究室メンバーによる今後のタスクとする。

## 1. 質問セットの作成

1. `app/eval/questions.example.yaml` を `app/eval/questions.yaml` としてコピーする。
2. 研究室の実際のOutline文書をもとに、20〜50問程度の「正解が分かっている質問」に
   差し替える。`expected_urls` には、その質問に対する正しい根拠文書のURL
   （`https://knowledge.lab.local/doc/...`、chiken-indexerがQdrantへ格納するものと
   同じ形式）を1つ以上指定する。
3. `questions.yaml` と、評価結果を置く `app/eval/results/` はコミットしない。
   研究室の文書のURLや内容を含み、このリポジトリは公開されているため、`.gitignore` で除外している。
   サーバの中だけに置き、必要ならバックアップ先へ手動でコピーする。
4. `type`（任意）で質問の種類を付けると、種類別の成績も出る。よくある質問だけでは弱点が見えないため、
   言い換え・題名にしかない語・答えのない質問・誤った前提の質問も入れておく。

## 2. 実行

```bash
docker compose run --rm eval
```

既定では `app/eval/questions.yaml` を読み込み、`http://api:8000` へ問い合わせて
Recall@1/3/5/10とMRRを標準出力へレポートする。

パラメータを変更する場合:

```bash
docker compose run --rm eval /app/questions.yaml --k 1,5,10
```

## 3. 結果の見方

```
評価対象: 25問
  [HIT ] rank=1  FlashAttentionを使うと学習が落ちる場合の対処法は？
  [MISS] rank=-  ...

Recall@1: 0.600
Recall@3: 0.760
Recall@5: 0.840
Recall@10: 0.880
MRR: 0.712
```

- `Recall@k`: 正解文書が上位k件以内に含まれた質問の割合。
- `MRR`: 正解文書が現れた順位の逆数の平均（上位に出るほど1に近づく）。

## 4. ハイブリッド検索との比較・RAG回答の評価（Phase 4）

```bash
docker compose run --rm eval /app/questions.yaml --mode semantic,hybrid --rag
```

- `--mode`: カンマ区切りで検索方式を指定する（`semantic` / `hybrid`、既定は `semantic`）。複数指定すると、
  方式ごとのレポートの後に比較表を出す
- `--rag`: 全質問を `POST /chat` に投げ、RAG回答を評価する（LLMの生成を待つため時間がかかる）

### 答えのない質問

`expected_urls: []` の質問は「知識ベースに答えがない質問」として扱う。検索のRecall/MRRの計算からは除き、
`--rag` では回答を控えたか（`abstained`）を評価する。「根拠がなければ回答を控える」動作の確認と、
`RAG_MIN_RERANK_SCORE` の調整に使うため、質問セットには答えのない質問も数問入れておく。

### 出力例

```
[検索方式の比較]
指標            semantic    hybrid
Recall@1         0.600     0.720
Recall@3         0.760     0.840
Recall@5         0.840     0.880
Recall@10        0.880     0.920
MRR              0.712     0.790

[RAG回答] 評価対象: 28問
  [引用OK] 3.2s  FlashAttentionを使うと学習が落ちる場合の対処法は？
  [未引用] 2.8s  ...
  [根拠MISS] 2.5s  ...
  [控えた] 0.4s  明日の研究室の天気は？
  ...

答えのある質問: 25問
  回答した割合:           0.920
  正解文書が根拠に入った: 0.880
  正解文書を引用した:     0.800
答えのない質問: 3問
  回答を控えた割合:       1.000
平均回答時間: 2.9秒
```

各質問のラベルの意味は次のとおり。

| ラベル | 意味 |
| --- | --- |
| `引用OK` | 正解文書を根拠にし、回答で引用した |
| `未引用` | 正解文書は根拠に入ったが、回答では引用しなかった |
| `根拠MISS` | 正解文書が根拠に入らなかった（検索・Rerank・しきい値の問題） |
| `控えた` | 回答を控えた。答えのある質問なら取りこぼし、答えのない質問なら正しい動作 |
| `回答した!` | 答えのない質問なのに回答した（誤答・幻覚のおそれ） |

### `RAG_MIN_RERANK_SCORE` の調整の目安

- 答えのある質問で `控えた` が多い → しきい値を下げる
- 答えのない質問で `回答した!` が出る → しきい値を上げる

Chunking設定（`INDEXER_CHUNK_SIZE` / `INDEXER_CHUNK_OVERLAP`、[indexer-setup.md](indexer-setup.md)参照）
を変えて再索引化・再評価し、スコアの変化を比較する運用を想定している（design書5.3節）。

## 5. 結果の保存と、変更前後の比較

検索やRAGの設定・コードを変えるときは、**1か所だけ変えて、同じ質問セットで前後を比べる**。

変更前の結果を保存する。

```bash
docker compose run --rm eval /app/questions.yaml --mode semantic,hybrid --rag --label "変更前" --output /app/results/before.json
```

変更後に、保存した結果と比べる。

```bash
docker compose run --rm eval /app/questions.yaml --mode semantic,hybrid --rag --label "変更後" --output /app/results/after.json --baseline /app/results/before.json
```

最後に、良くなった質問と悪くなった質問が出る。

```
[前回との比較] 前回: 2026-12-29T03:00:00+00:00（変更前）
  検索: hybrid: 比較25問, 改善2問, 悪化1問
    [悪化] 1位 → 4位  ...
    [改善] 圏外 → 1位  ...
```

- 平均が同じでも、直った質問と悪くなった質問が打ち消し合っていることがある。悪化した質問を必ず確認する。
- 30問程度では、平均の小さな差は誤差の範囲に入る。平均ではなく質問ごとの変化で判断する。
- LLMの回答は同じ条件でも揺れる。RAG回答の変化は、もう一度実行して同じ結果になるかを確かめる。
- 結果のJSONには回答の本文も入る。
- 既にあるファイルには上書きしない。別の名前を付ける。

## 6. 実験条件の記録（Issue #145）

検証環境の `staging.sh eval`（[staging-setup.md](staging-setup.md)）から実行すると、結果のJSONの `conditions` に
次の条件が自動で残る。`docker compose run` で直接実行したときは、すべて「不明」になる。その場合は `--label` に書いておく。

| 項目 | 内容 | 調べ方 |
| --- | --- | --- |
| `code` | `api`・`indexer`・`eval` それぞれのコミットと、未コミットの変更の有無（`dirty`） | `api` は起動したとき、`indexer` は索引を作ったとき、`eval` は評価したときの版 |
| `documents` | 文書の版（Issue #143 の `documents_sha256`） | 索引を作ったときの記録 |
| `index` | 索引の名前・チャンク数・チャンク設定・使ったEmbedding | チャンク数は評価時にQdrantで数える。ほかは索引を作ったときの記録 |
| `qdrant` | イメージの名前とdigest | 動いているコンテナ |
| `inference` | `embedding`・`reranker`・`llm` の、独立か共用か・イメージのdigest・モデル名・モデルファイルのハッシュ・量子化・起動設定 | 動いているコンテナ |
| `settings` | 検索・Rerank・LLMの設定（`API_*`・`LLM_*`・`RAG_*`） | 動いている `api` |

- **不明**: 取得できなかった項目。**未設定**: 設定されておらず、コードや推論サーバの既定値で動いている項目。
- 値を保存するのは、名前を決めた項目だけ。APIキー・接続先のアドレス・環境変数の一覧は保存しない。それ以外の
  設定や起動引数があれば、`unrecorded`・`unrecorded_settings` に**名前だけ**が残る。設定を増やしたときは、
  `app/staging/conditions.py` と `app/eval/chiken_eval/conditions.py` の一覧に足す。
- プロンプトや `temperature` のようにコードに書かれたものは、コミットで区別する。`dirty` が `true` の結果は、
  同じ条件をもう一度作れない。比べる評価は、コミットしてから行う。
- 共用の推論（Issue #148）は、共用であることだけを残す。モデルなどは「不明」になる。

`--baseline` で比べると、違っていた条件も出る。

```
  実験条件の違い: 2項目
    documents.sha256: 3f2a… → 91bc…
    settings.RAG_TOP_K: 5 → 8
  警告: 条件が2つ以上違います（documents, settings.RAG_TOP_K）。どの変更の影響か区別できません。
  警告: 文書の版が前回と違います。
  同じか確かめられない条件: llm.unrecorded
```

- 1つの変更で一緒に変わるもの（モデルの名前・ファイル・ハッシュなど）は、まとめて1つと数える。
  索引の名前とチャンク数は、一覧には出すが数えない。
- `compose.yaml` を書き換えてモデルを変えると、コードの版も変わるため、2つの違いとして警告が出る。
- この記録がない以前の結果とも、質問ごとの比較はできる。条件の違いは分からないと表示する。

## 既知の制約

- Phase 4の比較・RAG評価（4節）も、ユニットテスト（API呼び出しはrespxでモック）のみ実施済み。
  実際の計測はGPU機で行う。
- 本Issueの時点で実際のchiken-apiに対するend-to-end実行は未実施（開発環境にDockerが無く、
  評価対象の実文書も無いため）。ユニットテスト（`pytest`、API呼び出しはrespxでモック）
  のみ実施済み。
- 正解判定はURLの完全一致。将来、部分一致や複数正解の重み付けなど評価方法を拡張する
  余地がある。
