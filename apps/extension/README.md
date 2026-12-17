<img src="icons/icon-128.png" alt="" width="64" align="right" />

# EmbAId for Chrome

**English** · [繁體中文](README.zh-TW.md)

Ask any website a question, without an account. If the site already embeds EmbAId, the toolbar icon shows a ✓ badge and opens the site's own assistant. Otherwise the extension opens the same EmbAId widget on the page and answers from what you are reading.

## Install (developer mode)

1. Build the widget once; the build copies it into this folder as `vendor/widget.js`:

   ```bash
   cd apps/widget && node build.mjs
   ```

2. Open `chrome://extensions`, turn on **Developer mode**, choose **Load unpacked** and select `apps/extension`.
3. The extension talks to `http://localhost:8000` by default. To use another EmbAId server, open **Details → Extension options → Advanced**, enter its address and allow access when Chrome asks.

## How a guest answer works

- **First click:** the extension asks the server for an anonymous device token. No account and no personal data are involved.
- **Instant answer:** the extension answers from the readable text of the open page right away.
- **Rest of the site:** in the background, your browser reads up to 20 more pages of the same site, one per second. It obeys `robots.txt` and `noindex`/`nofollow`, and it sends no cookies, so only pages any visitor can see are read.
- **Private and temporary:** the text goes into a private index for your device and that site only. The index lives in the server's memory, is never added to a project or a conversation log, and is deleted after one hour without use.
- **Limits:** questions are limited per device (30 an hour) and per network address (200 a day) by default.

## Server settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `GUEST_ENABLED` | `true` | Turn guest answers off entirely. |
| `GUEST_CHAT_PROVIDER`, `GUEST_CHAT_MODEL` | project defaults | Model used for guest answers. |
| `GUEST_QUESTIONS_PER_DEVICE_HOUR` | `30` | Questions per device per hour; `0` disables the cap. |
| `GUEST_QUESTIONS_PER_IP_DAY` | `200` | Questions per client address per day; `0` disables the cap. |
| `GUEST_INDEX_IDLE_SECONDS` | `3600` | How long an unused site index is kept. |

The guest index is held in one API process. With several replicas, a guest's later question may reach a replica that has not seen the crawled pages; it is still answered from the open page.

## Permissions

- **Every site, read only for detection:** a small script looks for an EmbAId widget so the icon can show its badge. It reads nothing else and sends nothing.
- **`activeTab` and `scripting`:** open the widget on the tab you clicked.
- **`storage`:** keep your theme, the server address and the device token.
- **The server address:** localhost is allowed by default; any other server asks once.

Chrome internal pages, the Chrome Web Store, local files and PDFs are out of scope.
