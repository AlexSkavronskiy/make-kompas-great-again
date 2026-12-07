#!/bin/bash
# Один агент (по умолчанию ergo на Ollama Cloud) через Pi. Использование:
#   run_agent.sh <рабочая папка> <файл задания> <файл лога>
# Переменные: MODEL, PROVIDER, TOOLS (список, "none" = без инструментов), TIMEOUT (сек), PREAMBLE (файл, /dev/null = без).
# Окна не открываются: DISPLAY и WAYLAND_DISPLAY удаляются. Код выхода = код Pi; последний ответ агента в конце лога.
set -u
if [ $# -ne 3 ]; then
  echo "использование: $0 <рабочая папка> <файл задания> <файл лога>" >&2
  exit 2
fi
workdir=$1 task=$2 log=$3
here=$(cd "$(dirname "$0")" && pwd)
PI=${PI:-$HOME/.bun/bin/pi}
[ -x "$PI" ] || PI=$(command -v pi || echo "$PI")
MODEL=${MODEL:-ergo}
PROVIDER=${PROVIDER:-ollama-cloud}
TOOLS=${TOOLS:-read,find,grep,ls,edit,write,bash}
TIMEOUT=${TIMEOUT:-3600}
PREAMBLE=${PREAMBLE:-$here/preamble.md}
# Настройки Pi из проекта (.pi/agent, в .gitignore), если они там есть, иначе глобальные ~/.pi/agent.
repo_pi="$here/../../../../.pi/agent"
[ -d "$repo_pi" ] && export PI_CODING_AGENT_DIR=${PI_CODING_AGENT_DIR:-$(cd "$repo_pi" && pwd)}

[ -d "$workdir" ] || { echo "нет папки $workdir" >&2; exit 2; }
[ -f "$task" ] || { echo "нет файла задания $task" >&2; exit 2; }
mkdir -p "$(dirname "$log")"

prompt="$(cat "$PREAMBLE" "$task")"
if [ "$TOOLS" = "none" ]; then
  tool_flags=(--no-tools)
else
  tool_flags=(--tools "$TOOLS")
fi

# --no-mcp есть не во всех версиях Pi (0.73.1 с npm его не знает).
mcp_flags=()
"$PI" --help 2>/dev/null | grep -q -- '--no-mcp' && mcp_flags=(--no-mcp)

cd "$workdir" || exit 2
env -u DISPLAY -u WAYLAND_DISPLAY timeout "$TIMEOUT" "$PI" \
  --no-session --no-extensions "${mcp_flags[@]}" --no-skills --no-context-files \
  --provider "$PROVIDER" --model "$MODEL" "${tool_flags[@]}" \
  -p "$prompt" > "$log" 2>&1 < /dev/null
code=$?
echo "exit $code"
tail -c 4000 "$log"
exit $code
