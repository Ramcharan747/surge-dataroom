#!/bin/sh
# Joins src/ into one self-contained file: data-room.html
cd "$(dirname "$0")"
{
  cat src/head.html
  echo "<style>"; cat src/app.css; echo "</style></head>"
  cat src/body.html
  echo "<script>"; cat src/1-data.js src/2-content.js src/3-mark.js src/4-core.js src/5-room.js src/6-viewer.js src/7-trace.js src/8-dialogs.js; echo "</script></body></html>"
} > data-room.html
wc -c data-room.html
