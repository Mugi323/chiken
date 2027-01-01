<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/chiken_logo_v2_dark.png">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/chiken_logo_v2_light.png">
    <img src="docs/images/chiken_logo_v2_light.png" alt="Chiken logo" width="480">
  </picture>
</p>

<!-- <p align="center">
  研究室ノウハウ蓄積・段階拡張型検索/RAG基盤システム
</p> -->

## 概要

Chikenは、研究室内の1台のデスクトップPCをサーバとして利用し、Notionのような操作感で研究室ノウハウを蓄積・整理・共有する知識基盤です。

知識の蓄積（Outline Wiki）を土台に、Semantic Searchと、ローカルLLMによる出典付きのAI回答を備えています。既存文書の取り込みは未実装です。研究データを外部クラウドへ送らないことを基本方針とします。

## できること

入口はポータル（`https://portal.lab.local/`）です。ここから各機能を開きます。

| 機能 | 内容 |
|---|---|
| Outline | 実験手順・トラブル事例・会議メモなどを書いて共有する |
| Search | 文書を検索する。AIに質問して、出典付きの回答を得る。続けて質問すると、それまでの会話を踏まえて答える |
| Points | 公開した文書の数と文字数に応じた、貢献ポイントのランキングを見る |

このほか、利用者の新規登録と、データの自動バックアップの機能があります。

## 最も重要な考え方

Chikenの中心はOutlineに保存された知識です。Outlineだけでも価値が成り立つようにします。Qdrantの索引、Embedding、RAG、LLMと、今後追加する文書取り込み処理は、すべて再構築・交換可能な派生機能です。知識資産を特定のAI技術へ依存させません。

回答の正本はAIではなくOutline原文とし、検索結果・回答には原文タイトルとOutlineへのリンクを付けます。

## システム構成

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/system_architecture_dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/images/system_architecture_light.svg">
    <img src="docs/images/system_architecture_light.svg" alt="Chikenのシステム構成図。ブラウザからCaddyを通って、Outline・Authentik・APIにつながる。文書はOutlineからIndexerを経て、EmbeddingとQdrantに渡る。質問はCaddyからAPIに届き、APIがEmbedding・Qdrant・Reranker・LLMを使って答える。" width="880">
  </picture>
</p>

- **文書を索引に入れる流れ（緑の破線）**: IndexerがOutlineから全員閲覧可Collectionの公開済み文書を定期的に取り出し、EmbeddingでベクトルにしてQdrantへ保存します。
- **質問に答える流れ（青の実線）**: APIがEmbeddingとQdrantで関連する文書を探します。検索はここまでで結果を返し、AI回答はさらにRerankerで並べ替え、LLMで出典付きの回答文を作ります。

## フェーズ構成

| Phase | 名称 | 状態 | 内容 | 主な技術 |
|---|---|---|---|---|
| Phase 1 | Chiken Knowledge | 実装済み | Outline Wikiによる知識蓄積・検索・権限管理 | Outline + Authentik + PostgreSQL + Redis + Caddy |
| Phase 2 | Document Import / Knowledge Circulation | **未実装** | 既存文書の取り込み・下書き生成 | 未定 |
| Phase 3 | Chiken Search | 実装済み | Outline文書のSemantic Search | Qdrant + Qwen3-Embedding-0.6B |
| Phase 4 | Chiken AI | 実装済み | 出典付きRAG回答（ローカルLLM） | llama.cpp + Qwen3-Reranker-0.6B |

各Phaseは単独で利用価値を持ち、後段のAI機能が停止してもPhase 1の知識蓄積・閲覧は継続できます。

- **Phase 1**: 研究者がポータルからOutlineを開き、実験手順・トラブル事例・会議メモなどを蓄積する。
- **Phase 2（未実装）**: PDF・Word・PowerPoint・Markdown等を取り込み、Outline下書きとして生成する計画。研究者が確認・公開した後に検索/RAG対象へ反映する。
- **Phase 3**: 公開済み知識をIndexerで索引化し、Embedding + QdrantによるSemantic Searchを提供する。検索結果から元のOutlineページを開ける。
- **Phase 4**: Keyword Search・Reranker・ローカルLLMを組み合わせ、RAGによる出典付き回答を提供する。根拠がない場合は回答を控える。

詳細は設計書（[docs/system_design_v1.4.md](docs/system_design_v1.4.md)）を参照してください。

## 設計方針

- **知識の正本はOutline**: 検索索引・Embedding・LLMはいつでも再構築できる派生物として扱う。
- **クローズド運用**: 外部公開はせず、研究室LANからのみReverse Proxy経由で接続する。
- **権限漏洩の防止**: Phase 3以降で検索索引を追加する際、Outline側の閲覧権限より広く検索/AI回答に文書が漏れないようにする（権限フィルタが完成するまでは全員閲覧可Collectionのみ索引対象とする）。
- **交換可能なコンポーネント**: モデルやミドルウェアは要件（日本語性能・ライセンス・GGUF提供状況など）に応じて差し替え可能とする。

## ディレクトリ構成

```
chiken/
├─ app/                  # アプリ本体と実行設定
│  ├─ compose.yaml       # 全サービスの構成（compose.cpu.yaml・compose.data.yaml は追加設定）
│  ├─ portal/            # ポータル（入口の画面）
│  ├─ search-ui/         # 検索・AI回答の画面
│  ├─ points-ui/         # 貢献ポイントの画面
│  ├─ api/               # 検索・AI回答・貢献ポイントのAPI
│  ├─ indexer/           # Outlineの文書を検索用の索引に入れる処理
│  ├─ eval/              # 検索の評価ツール
│  ├─ authentik/         # ログイン基盤（Authentik）の設定
│  ├─ reverse-proxy/     # Reverse Proxy（Caddy）の設定
│  ├─ config/            # 環境変数のテンプレート
│  └─ scripts/           # 運用スクリプト（起動・停止、バックアップ、復元の練習など）
├─ docs/                 # 運用・設計資料
│  ├─ system_design_v1.4.md
│  ├─ design/            # 機能ごとの手順書
│  └─ images/            # ロゴ・図版
└─ .github/              # PRテンプレート、CI
```

## リリースブランチ

研究室サーバへの導入は、安定版ブランチ `release/v2-points`
（タグ `v2.1.0`。Phase 1・3・4に、貢献ポイント・バックアップと復元の練習などを加えた版）から行います。
`main`は開発の最新状態を追跡するため、サーバ導入時は必ずリリースブランチを指定してください。

```bash
git clone -b release/v2-points https://github.com/Mugi323/chiken.git chiken
```

既存のサーバを切り替える場合は、[release-guide.md](docs/design/release-guide.md) の手順に従ってください
（ブランチの切り替えだけでは、APIなどが古いまま残ります）。

Phase 4ではLLM・Rerankerのモデル配置などが追加で必要です。
[LLM](docs/design/llm-setup.md)・[Reranker](docs/design/reranker-setup.md)・
[RAG](docs/design/rag-setup.md) の各手順を参照してください。

Phase 1〜3のみの旧安定版（`release/v1-no-rag`）は廃止しました。その時点の状態は
タグ `v1.0.0` で参照できます。1つ前の安定版は `release/v2-rag`（タグ `v2.0.0`）です。

導入手順は [docs/design/linux-server-deployment.md](docs/design/linux-server-deployment.md) を参照してください。

### リリースブランチの運用ルール

リリースブランチは「導入済みの安定版」を固定するためのブランチであり、新機能は入れません。

| 変更の種類 | 流れ |
|---|---|
| 新機能 | `feat/*` → PR → `main`（リリースブランチには入れない） |
| サーバ運用中のバグ修正 | `fix/*` → PR → `release/*` → リリースブランチを `main` にマージして戻す |
| 次の安定版 | `main` から `release/v2-<概要>` を新規作成 → サーバをそのブランチに切り替えて確認 → 問題がなければタグを打ち、本節の案内を直す |

- リリースブランチ向けの修正ブランチは、リリースブランチから作成し、PRのbaseもリリースブランチにする。
- リリースブランチで行った修正は、次のリリースで再発しないよう必ず `main` へ戻す。
- 新機能を現行の安定版へ個別に取り込む（`git cherry-pick`）のは例外扱いとし、PRで理由を明記する。
- リリース時点および修正の反映時に `v<メジャー>.<マイナー>.<パッチ>` 形式のタグを打つ（例: `v1.0.0`, `v1.0.1`）。
  タグは、サーバで動作を確認した後に打つ。
- サーバは常にリリースブランチで動かし、サーバ上でコードを直接編集しない。直すときはPRを出す。
- 切り替えの手順と、問題があったときに前の版へ戻す手順は
  [docs/design/release-guide.md](docs/design/release-guide.md) を参照。

## 開発フロー

GitHub Flowを採用し、「1 Issue = 1変更目的 = 1 Pull Request」を原則とします。

```
Issue作成 → ブランチ作成 → 実装 → Push → Pull Request → CI → 自己レビュー → Squash merge → Issue close
```

- ブランチ名: `feat/<issue番号>-<概要>` / `fix/<issue番号>-<概要>` / `docs/<issue番号>-<概要>` / `chore/<issue番号>-<概要>`
- PR本文には `Closes #<Issue番号>`・変更内容・確認方法・確認結果を記載する。
- mainへ直接pushせず、CIが成功していることをマージ条件とする（初期はApprove必須化を見送り、自己レビューを必須とする）。

## コミット規約

| 絵文字 | プレフィックス | 用途 |
|---|---|---|
| ✨ | feat: | 新機能 |
| 🐛 | fix: | バグ修正 |
| 🔧 | chore: | 設定・環境整備 |
| 📝 | docs: | ドキュメント |
| ♻️ | refactor: | リファクタリング |
| 🔒 | security: | セキュリティ対応 |
| 🧪 | test: | テスト |

## 関連ドキュメント

- **全体の設計を知る**: [システム設計書 v1.4](docs/system_design_v1.4.md)
- **サーバに導入する**: [導入手順](docs/design/linux-server-deployment.md)・[Reverse Proxy](docs/design/reverse-proxy-setup.md)・[Authentik](docs/design/authentik-setup.md)・[データの保存先](docs/design/data-dir-setup.md)
- **日々の運用をする**: [起動・停止などのスクリプト](docs/design/scripts-usage.md)・[版の切り替えと戻し方](docs/design/release-guide.md)・[バックアップからの復元](docs/design/restore-guide.md)・[AI系イメージの版の更新](docs/design/ai-image-versions.md)
- **画面を確認する**: [ポータル](docs/design/portal-setup.md)・[Search](docs/design/search-ui-setup.md)・[Points](docs/design/points-setup.md)
- **検索を設定・評価する**: [Qdrant・Embedding](docs/design/search-infra-setup.md)・[Indexer](docs/design/indexer-setup.md)・[検索API](docs/design/search-api-setup.md)・[検索の評価](docs/design/search-eval-setup.md)
- **AI回答を設定する**: [LLM](docs/design/llm-setup.md)・[Reranker](docs/design/reranker-setup.md)・[RAG](docs/design/rag-setup.md)
- **GPUのない開発機で動かす**: [CPU用の起動方法](docs/design/cpu-dev-setup.md)
