# EmbAId Page Chat for Chrome

**English** · [繁體中文](README.zh-TW.md)

This unpacked Chrome extension adds a floating question panel to the page you are reading. It uses your self-hosted EmbAId API and the chat model configured for the project you connect.

## Local setup

1. Start the EmbAId API and Dashboard from a revision that includes `POST /v1/page-chat`. Verify the project's chat provider is configured. See the [project quick start](../../README.md#getting-started).
2. In your Dashboard project, open **Embed**, go to **API keys**, and choose **Create key**. Set the type to **Sandbox** and leave **Allowed origins** empty. Copy the `sbx_` key; it is shown only once.

   > [!IMPORTANT]
   > Page chat accepts only a **Sandbox** key with no allowed origins. A Publishable (`pub_…`) key, the kind used to embed the widget, or a Sandbox key with allowed origins is rejected with `403`.

3. Open `chrome://extensions` in Chrome, turn on **Developer mode**, and choose **Load unpacked**. Select this `apps/extension` folder. There is no build step.
4. Open **Details → Extension options** for EmbAId Page Chat. Enter the API origin, for example `http://localhost:8000`, and the sandbox key. Choose **Save and allow API host**, then grant access to that host in Chrome. Remote APIs use HTTPS. Use the API port from your deployment.
5. Open a regular website, click the EmbAId toolbar icon, and check the destination shown in the panel. Type a question and press **Send**. **Source page** links to the page used for the answer.

## What leaves the page

- The toolbar click opens the panel in the current tab. **Send** reads up to 12,000 characters of rendered text from the main content, an article, or the document body. It skips common navigation, form, and iframe content. A long page may be only partially represented.
- The extension sends one question, the extracted text, and the page URL without the query or fragment to your configured API. The configured model provider receives the question and page text to answer it. Follow your provider's rules for sensitive material.
- EmbAId's page-chat endpoint leaves the request out of the project's knowledge base and conversation history. The panel holds the latest response until it closes or the page reloads. Each question stands alone.
- Chrome grants temporary `activeTab` access on the toolbar click. It asks separately for the configured API host. Chrome's host grant covers the host's ports, and the extension sends requests to the exact configured API origin and port. **Disconnect** removes the saved connection and requests removal of its host grant.

Chrome internal pages, the Chrome Web Store, local files, PDFs rendered by Chrome, and iframe content are outside this prototype's scope. A website owner can independently deploy the [EmbAId widget](../../README.md) on their own website for visitors without this extension.
