import type { Locale } from "@/lib/i18n";

const ZH_TW_EXACT_MESSAGES: Record<string, string> = {
  "Crawling is disallowed by the website's robots.txt policy.":
    "目標網站的 robots.txt 政策禁止爬取。",
  "The website requires authentication (HTTP 401).": "網站需要驗證權限（HTTP 401）。",
  "The website returned 403 Forbidden.": "網站拒絕存取（HTTP 403 Forbidden）。",
  "The website page was not found (HTTP 404).": "找不到該網頁（HTTP 404）。",
  "The website rate limited this crawl (HTTP 429). Try again later.":
    "網站限制了爬取頻率（HTTP 429），請稍後再試。",
  "The website address could not be safely reached.": "基於安全限制，無法連線至該網址。",
  "The website could not be reached due to a connection or timeout error.":
    "連線失敗或逾時，無法存取該網站。",
  "The website could not be fetched. Check the URL and try again.":
    "無法擷取該網站內容，請確認網址後再試。",
  "Ingestion failed due to an internal error.": "處理來源時發生內部錯誤。",
  "The crawl found no readable pages.": "找不到含可讀內容的頁面。",
  "The crawl stopped before it could finish.": "爬取在完成前停止，請重試。",
  "Discovery was incomplete. Previous pages were kept.": "這次沒能探索完整個網站，先保留之前爬到的頁面。",
};

const SERVER_ERROR_PATTERN = /^The website returned a server error \(HTTP (\d{3})\)\.$/;
const GENERIC_HTTP_PATTERN = /^The website returned HTTP (\d{3})\.$/;

/** Localizes known backend crawl failure messages while preserving unknown errors verbatim. */
export function formatSourceError(error: string, locale: Locale): string {
  if (locale !== "zh-TW") return error;

  const exact = ZH_TW_EXACT_MESSAGES[error];
  if (exact) return exact;

  const serverMatch = SERVER_ERROR_PATTERN.exec(error);
  if (serverMatch) return `網站伺服器發生錯誤（HTTP ${serverMatch[1]}）。`;

  const httpMatch = GENERIC_HTTP_PATTERN.exec(error);
  if (httpMatch) return `網站回傳錯誤狀態（HTTP ${httpMatch[1]}）。`;

  return error;
}
