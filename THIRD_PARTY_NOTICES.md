# サードパーティのソフトウェアとモデル

このリポジトリに含まれているのは KoeShot 自身のソースコードだけで、第三者のコードやバイナリ、モデルは含まれていません。
以下は、`KoeShot.bat`（uv）が初回起動時に、利用者の PC へ PyPI と Hugging Face から直接ダウンロードするものです。
それぞれ配布元のライセンスに従います。

## 音声認識モデル

| 名前 | ライセンス | 配布元 |
|---|---|---|
| faster-whisper-large-v3-turbo（OpenAI Whisper large-v3-turbo を CTranslate2 形式に変換したもの） | MIT | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo |
| （元のモデル）OpenAI Whisper large-v3-turbo | MIT | https://huggingface.co/openai/whisper-large-v3-turbo |
| Silero VAD（無音判定。faster-whisper に同梱） | MIT | https://github.com/snakers4/silero-vad |

`config.json` の `model` を `"small"` にした場合は Systran/faster-whisper-small（MIT）を使います。

## Python パッケージ

`uv.lock` で固定している版です。

| パッケージ | 版 | ライセンス | URL |
|---|---|---|---|
| anyio | 4.16.0 | MIT | https://github.com/agronholm/anyio |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click |
| colorama | 0.4.6 | BSD-3-Clause | https://github.com/tartley/colorama |
| ctranslate2 | 4.9.1 | MIT | https://github.com/OpenNMT/CTranslate2 |
| customtkinter | 6.0.0 | CC0-1.0 | https://github.com/TomSchimansky/CustomTkinter |
| darkdetect | 0.8.0 | BSD-3-Clause | https://github.com/albertosottile/darkdetect |
| faster-whisper | 1.2.1 | MIT | https://github.com/SYSTRAN/faster-whisper |
| filelock | 4.3.2 | MIT | https://github.com/tox-dev/filelock |
| flatbuffers | 25.12.19 | Apache-2.0 | https://github.com/google/flatbuffers |
| fsspec | 2026.9.0 | BSD-3-Clause | https://github.com/fsspec/filesystem_spec |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| hf-xet | 1.8.0 | Apache-2.0 | https://github.com/huggingface/xet-core |
| httpcore2 | 2.17.0 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx2 | 2.17.0 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| huggingface_hub | 2.5.0 | Apache-2.0 | https://github.com/huggingface/huggingface_hub |
| idna | 3.20 | BSD-3-Clause | https://github.com/kjd/idna |
| mss | 10.2.0 | MIT | https://github.com/BoboTiG/python-mss |
| numpy | 2.4.6 | BSD-3-Clause ほか（0BSD, MIT, Zlib, CC0-1.0） | https://github.com/numpy/numpy |
| onnxruntime | 1.32.0 | MIT | https://github.com/microsoft/onnxruntime |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | https://github.com/pypa/packaging |
| pillow | 13.0.0 | MIT-CMU | https://github.com/python-pillow/Pillow |
| protobuf | 7.36.2 | BSD-3-Clause | https://github.com/protocolbuffers/protobuf |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| PyYAML | 6.0.4 | MIT | https://github.com/yaml/pyyaml |
| sounddevice | 0.5.6 | MIT | https://github.com/spatialaudio/python-sounddevice |
| tokenizers | 0.23.3 | Apache-2.0 | https://github.com/huggingface/tokenizers |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | https://github.com/tqdm/tqdm |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |

Python 本体（uv が自動でダウンロードする場合）は PSF License です。

## アイコンとフォント

- アプリのアイコン（`koeshot/assets/icon.ico`、`icon.png`）は KoeShot 用に作ったもので、KoeShot と同じ MIT License です（`tools/make_icon.py` で生成）。
- 画面の文字とボタンのアイコンには、Windows に入っているフォント（Yu Gothic UI、Segoe UI Variable、Segoe Fluent Icons / Segoe MDL2 Assets）を使います。フォント自体はこのリポジトリに含めておらず、配布もしません。

## パッケージに同梱されているバイナリについて

- **sounddevice**: PortAudio（MIT）を同梱しています。ASIO 対応版の DLL（Steinberg ASIO SDK）も入っていますが、KoeShot は使いません（環境変数 `SD_ENABLE_ASIO` を設定しない限り読み込まれません）。
- **ctranslate2**: Intel OpenMP ランタイム（`libiomp5md.dll`）と、NVIDIA cuDNN の小さな本体（`cudnn64_9.dll`）を同梱しています。KoeShot は CPU でしか動かさないので、CUDA / cuDNN の機能は使いません。
- **onnxruntime**: 同梱している第三者コードのライセンスは、パッケージ内の ThirdPartyNotices に記載されています。

## 意図的に使っていないもの

- **PyAV（FFmpeg）**: faster-whisper は音声ファイルの読み込みに PyAV を使いますが、PyAV に同梱の FFmpeg には GPL の x264 / x265 が含まれます。KoeShot は録音データを直接渡すので不要なため、`pyproject.toml` で依存から外しています。
- **NVIDIA CUDA ライブラリ（cuBLAS など）**: GPU 処理は使わないので入れていません。

## 将来、ライブラリやモデルを同梱して配布する場合

zip や exe にまとめて配布する場合は、ソースだけを配る今の形と違い、上記を自分で再配布することになります。その場合は次が必要です。

- 上記それぞれのライセンス本文と著作権表示を同梱する
- ctranslate2 同梱の `cudnn64_9.dll`（NVIDIA のライセンス）と `libiomp5md.dll`（Intel のライセンス）の扱いを確認する（CPU だけなら外しても動くかを確認して外すのが簡単）
- sounddevice の ASIO 対応版 DLL（`*-asio.dll`）を外す
