# Upstream 調査

調査日 2026-11-23（日本時間）。表は確認したリビジョンを示す。PromptNote の実装には仕様と操作例を参考にした。

| 参照先 | 確認したリビジョンと資料 | ライセンス |
|---|---|---|
| AUTOMATIC1111 Stable Diffusion WebUI | [`82a973c` Prompt parser](https://github.com/AUTOMATIC1111/stable-diffusion-webui/blob/82a973c04367123ae98bd9abdf80d9eda9b910e2/modules/prompt_parser.py)、[Extra networks](https://github.com/AUTOMATIC1111/stable-diffusion-webui/blob/82a973c04367123ae98bd9abdf80d9eda9b910e2/modules/extra_networks.py) | AGPL-3.0 |
| ComfyUI | [`5ea159f` tokenizer](https://github.com/Comfy-Org/ComfyUI/blob/5ea159fa614bca9fb38a25a099189d6d0b4f3597/comfy/sd1_clip.py)、[Anima encoder](https://github.com/Comfy-Org/ComfyUI/blob/5ea159fa614bca9fb38a25a099189d6d0b4f3597/comfy/text_encoders/anima.py) | GPL-3.0 |
| ComfyUI frontend | [`bf3135b` choice とコメント](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bf3135be23cb55da907e7ae0dcc20b73de61d65d/packages/shared-frontend-utils/src/formatUtil.ts)、[キュー投入時の処理](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bf3135be23cb55da907e7ae0dcc20b73de61d65d/src/extensions/core/dynamicPrompts.ts) | GPL-3.0 |
| Dynamic Prompts | [`2750abb` Syntax Guide](https://github.com/adieyal/dynamicprompts/blob/2750abb9c3905ddc6e9096e462fd2a34533486c1/docs/SYNTAX.md)、[parser](https://github.com/adieyal/dynamicprompts/blob/2750abb9c3905ddc6e9096e462fd2a34533486c1/src/dynamicprompts/parser/parse.py) | MIT |
| A1111 Dynamic Prompts 拡張 | [`de056ff` README](https://github.com/adieyal/sd-dynamic-prompts/tree/de056ff8d80e4ad120e13a90cf200f3383f427c6) | MIT |
| ComfyUI Impact Pack | [`e98ec4a` wildcard 実装](https://github.com/ltdrdata/ComfyUI-Impact-Pack/blob/e98ec4afb0d917b2848d1454b160395e805e7522/modules/impact/wildcards.py)、[ComfyOrg 側の公開資料](https://github.com/comfyorg/comfyui-impact-pack#wildcards-nodes) | GPL-3.0 |
| Impact Pack チュートリアル | [`0a4c40b` ImpactWildcard](https://github.com/ltdrdata/ComfyUI-extension-tutorials/blob/0a4c40b2eafa9dedd7cbab9c8c8fc0a0873461f8/ComfyUI-Impact-Pack/tutorial/ImpactWildcard.md) | リポジトリにライセンス表示なし |
| Anima | [model card](https://huggingface.co/circlestone-labs/Anima)、[`6e0b2da` リビジョン履歴](https://huggingface.co/circlestone-labs/Anima/commits/main) | CircleStone Labs Non-Commercial License |
| Qwen3-0.6B-Base | [`da87bfb` tokenizer 設定](https://huggingface.co/Qwen/Qwen3-0.6B-Base/blob/da87bfb608c14b7cf20ba1ce41287e8de496c0cd/tokenizer_config.json)、[リビジョン履歴](https://huggingface.co/Qwen/Qwen3-0.6B-Base/commits/main) | Apache-2.0 |
| ComfyUI Autocomplete Plus Plus | [`cd0603d` 補完と辞書](https://github.com/michikora/ComfyUI-Autocomplete-Plus-Plus/tree/cd0603dcd93d6ce66c815c8d78e2e49a71fda8b4) | MIT |
| sd-webui-prompt-all-in-one | [`266fdaf` 入力・履歴・お気に入り](https://github.com/Physton/sd-webui-prompt-all-in-one/tree/266fdaf67c5c09eed5cb9aae84d2897ca42190) | MIT |
| ComfyUI Prompt Manager | [`16d2d85` 検索、タグ、レーティング](https://github.com/ComfyAssets/ComfyUI_PromptManager/tree/16d2d85f111affc02de35a0943185b4b77a64c7a) | MIT |
| Stable Diffusion Prompt Reader | [`b762e55` 画像形式・生成情報](https://github.com/receyuki/stable-diffusion-prompt-reader/tree/b762e5584b79adac1e609728ce3835e7961f550d) | MIT |

## 実装に反映した仕様

- A1111 は `[from:to:when]`、`[to:when]`、`[from::when]`、`[a|b]` を区別する。Attention の強調・弱調、`BREAK`、Extra Network の構文を認識し、schedule は生成ステップ依存のため原文のまま扱う。[A1111 Prompt parser](https://github.com/AUTOMATIC1111/stable-diffusion-webui/blob/82a973c04367123ae98bd9abdf80d9eda9b910e2/modules/prompt_parser.py)
- ComfyUI 内蔵の choice は対応ウィジェットのキュー投入時に解決される。選択肢端の空白を保持し、エスケープした `{`、`}`、`|` を文字として扱う。PromptNote は編集中の URL と未知のペイロードを保護するため、frontend のコメント除去をそのまま適用しない。[ComfyUI frontend](https://github.com/Comfy-Org/ComfyUI_frontend/blob/bf3135be23cb55da907e7ae0dcc20b73de61d65d/packages/shared-frontend-utils/src/formatUtil.ts)
- Dynamic Prompts は `${name:default}`、`${name?=value}`、`${name=!value}`、`%{outer ...$$inner}` を使用する。コメントは行頭または空白の直前の `#` から始まり、行末の単独 `#` も含む。現在のパーサー実装に合わせて、Wildcard パスの変数と、パラメータ中の入れ子括弧・エスケープしたカンマ・展開式も扱う。[Dynamic Prompts parser](https://github.com/adieyal/dynamicprompts/blob/2750abb9c3905ddc6e9096e462fd2a34533486c1/src/dynamicprompts/parser/parse.py)
- 2 つの値を持つ LoRA の解釈は Runtime に依存する。A1111 では text encoder と U-Net の順で、名前付きの te と unet も使える。Impact Wildcard Encode では model weight と CLIP weight の順で、CLIP weight を省略すると model weight を使う。LBW とローダー指定の追加ペイロードは原文で保持する。[A1111 LoRA](https://github.com/AUTOMATIC1111/stable-diffusion-webui/blob/82a973c04367123ae98bd9abdf80d9eda9b910e2/extensions-builtin/Lora/extra_networks_lora.py) [ImpactWildcard の説明](https://github.com/ltdrdata/ComfyUI-extension-tutorials/blob/0a4c40b2eafa9dedd7cbab9c8c8fc0a0873461f8/ComfyUI-Impact-Pack/tutorial/ImpactWildcard.md)
- Anima Base、Aesthetic、Turbo は同じ公式カードに掲載される。Aesthetic では正負とも score タグの省略を Info で案内し、Base と Turbo では `score_1`〜`score_9` を underscore 診断から除外する。Artist の `@`、カテゴリの推奨順、強めの weight の案内もカードを参照した。カンマ後の ASCII スペースは、空白でトークン分割が変わり得ることを踏まえた PromptNote のスタイル規則。[Anima Prompting](https://huggingface.co/circlestone-labs/Anima#prompting) [Qwen3 tokenizer](https://huggingface.co/Qwen/Qwen3-0.6B-Base/blob/da87bfb608c14b7cf20ba1ce41287e8de496c0cd/tokenizer_config.json)

Seed の再現範囲は PromptNote のランタイム設定、サンプラー、Wildcard 内容の組み合わせ。同じ整数から外部ランタイムと同じ乱数列を得られる契約は、MVP の互換範囲外とした。
