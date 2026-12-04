`marginal doctor` checks each model served by Ollama: that a server answers at
its `base_url` and has the model pulled (`qwen3` also matches `qwen3:latest`),
with the `ollama serve` or `ollama pull` that fixes it. One read-only request
per model, no model call.

([PR-PENDING](https://github.com/exactml/marginal/pulls) by [@exactml](https://github.com/exactml))
