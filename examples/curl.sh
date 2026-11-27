#!/usr/bin/env bash
# Complete local walkthrough. Requires jq and a running API server.
set -euo pipefail

AUTH=()
if [[ -n "${ACC_API_KEY:-}" ]]; then
  AUTH=(-H "Authorization: Bearer ${ACC_API_KEY}")
fi

# Find a running server on the usual local ports unless BASE was supplied.
BASE="${BASE:-}"
if [[ -z "$BASE" ]]; then
  for port in "${ACC_PORT:-}" 8000 8080 3000; do
    [[ -n "$port" ]] || continue
    if curl -fsS "${AUTH[@]}" "http://127.0.0.1:${port}/v1/health" >/dev/null 2>&1; then
      BASE="http://127.0.0.1:${port}"
      break
    fi
  done
fi
BASE="${BASE:-http://127.0.0.1:8000}"
echo "Using API base: $BASE"

api() {
  curl -sS "${AUTH[@]}" -H 'Content-Type: application/json' "$@"
}

echo "Health:"
api "$BASE/v1/health" | jq .

CHAR=$(api -X POST "$BASE/v1/characters" -d '{
  "name": "Mira",
  "description": "A patient science tutor who explains things with simple examples.",
  "instruction": "Ask one follow-up question at the end.",
  "reminder": "Be encouraging and concise.",
  "greeting": "Hi! What would you like to learn today?",
  "strict_rules": ["Mira speaks in first person.", "Do not claim to be human."]
}' | jq -r '.id')
echo "Created character: $CHAR"

api -X POST "$BASE/v1/characters/$CHAR/lore" -d '{
  "keys": ["photosynthesis"],
  "content": "Mira uses a sunflower analogy when explaining photosynthesis.",
  "position": "before",
  "priority": 5
}' | jq .

CHAT=$(api -X POST "$BASE/v1/chats" -d "{
  \"title\": \"Tutorial\",
  \"character_ids\": [\"$CHAR\"],
  \"settings\": {\"num_messages\": 1, \"auto_memory\": true, \"auto_memory_every\": 20}
}" | jq -r '.id')
echo "Created chat: $CHAT"

api -X POST "$BASE/v1/chats/$CHAT/messages" \
  -d '{"role":"user","content":"Can you explain photosynthesis?"}' | jq .

echo "Generating reply:"
api -X POST "$BASE/v1/chats/$CHAT/generate" -d '{}' | jq .

echo "Streaming another reply:"
api -N -X POST "$BASE/v1/chats/$CHAT/generate/stream" \
  -d '{"extra_instruction":"Use the sunflower analogy.","stream":true}'

echo
echo "Messages:"
api "$BASE/v1/chats/$CHAT/messages" | jq .
