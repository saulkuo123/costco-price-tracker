#!/bin/bash
# 重新產生示範影片：bash demo/tools/make-demo.sh [網站資料夾]
# 需要 macOS、Google Chrome、Node 22 以上和 Xcode Command Line Tools，不用安裝其他套件。
set -euo pipefail
tools=$(cd "$(dirname "$0")" && pwd)
demo=$(dirname "$tools")
site=${1:-$(dirname "$demo")/site}
hero=1487739 # 主角商品的品號，要跟 stage.js 的 HERO 一樣
work=/tmp/costco-demo/$(date +%Y%m%d-%H%M%S)

if [ ! -f "$site/p/$hero.html" ]; then
  echo "找不到 $site/p/$hero.html，請先產生網站" >&2
  exit 1
fi
mkdir -p "$work/site/p" /tmp/costco-demo/photos
ln -s /tmp/costco-demo/photos "$work/photos" # 商品照片只下載一次
ln -s "$work/frames" "$work/site/frames"     # 讓 preview.mjs 讀得到逐格圖片
cp -R "$site/index.html" "$site/assets" "$site/data" "$work/site/"
cp "$site/p/$hero.html" "$work/site/p/"
cp "$tools/stage.html" "$tools/stage.css" "$tools/stage.js" "$work/site/"

swiftc -O -suppress-warnings "$tools/encode.swift" -o "$work/encode" & first=$!
swiftc -O -suppress-warnings "$tools/check.swift" -o "$work/check" & second=$!
python3 -I "$tools/serve.py" "$work/site" & server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
wait "$first"
wait "$second"
if ! kill -0 "$server" 2>/dev/null; then
  echo "本機網頁伺服器沒有啟動，8791 可能被其他程式占用" >&2
  exit 1
fi

node "$tools/render.mjs" "$work" video 6
python3 -I "$tools/sound.py" "$work/sounds.json" "$work/sound.wav"
node "$tools/preview.mjs" "$work" "$work/preview.webp" & preview=$!
"$work/encode" "$work/frames" 30 "$work/demo.mp4" 0.60 "$work/sound.wav"
"$work/check" "$work/demo.mp4" "$work/frames" # 有錯格就停在這裡，不會蓋掉舊影片
wait "$preview"

cp "$work/demo.mp4" "$demo/costco-price-demo.mp4"
cp "$work/preview.webp" "$demo/preview.webp"
echo "完成：${demo}/costco-price-demo.mp4（逐格圖片在 ${work}）"
