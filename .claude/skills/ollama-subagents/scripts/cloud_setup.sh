#!/bin/bash
# Подготовка Pi в облачной сессии Claude Code (контейнер Linux). Ключ берётся из переменной OLLAMA_API_KEY
# окружения (в файлы не пишется: в models.json только имя переменной). Нужен разрешённый сетью адрес ollama.com.
set -eu
command -v pi >/dev/null || [ -x "$HOME/.bun/bin/pi" ] || npm install -g --silent @mariozechner/pi-coding-agent
dir=${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}
mkdir -p "$dir"
if [ ! -f "$dir/models.json" ]; then
  cat > "$dir/models.json" <<'JSON'
{
  "providers": {
    "ollama-cloud": {
      "baseUrl": "https://ollama.com/v1",
      "api": "openai-completions",
      "apiKey": "OLLAMA_API_KEY",
      "compat": { "supportsDeveloperRole": false, "supportsReasoningEffort": false },
      "models": [
        { "id": "ergo", "reasoning": true, "contextWindow": 1000000, "maxTokens": 128000 }
      ]
    }
  }
}
JSON
fi
[ -n "${OLLAMA_API_KEY:-}" ] || echo "нет переменной OLLAMA_API_KEY: задайте её в настройках облачного окружения" >&2
code=$(curl -s -m 15 -o /dev/null -w "%{http_code}" https://ollama.com/api/version || true)
[ "$code" = "200" ] || echo "ollama.com недоступен (код $code): разрешите адрес в сети облачного окружения" >&2
echo "Pi: $(command -v pi || echo "$HOME/.bun/bin/pi"), настройки: $dir"
