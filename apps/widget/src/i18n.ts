import type { Locale } from "./types";

export const DEFAULT_LOCALE: Locale = "zh-TW";

const zhTW = {
  launcherOpen: "開啟客服對話",
  launcherClose: "收合對話視窗",
  panelLabel: "客服對話視窗",
  logLabel: "對話紀錄",
  botNameDefault: "AI 助理",
  greetingDefault: "嗨，有什麼可以幫你的嗎？",
  startersLabel: "你可以這樣問",
  inputLabel: "輸入你的問題",
  inputPlaceholder: "輸入訊息…",
  send: "送出",
  poweredBy: "Powered by",
  close: "關閉",
  thinking: "正在查詢資料…",
  citationsLabel: "參考資料",
  citationSnippet: "查看原文",
  citationNumber: "參考資料 {n}：{title}",
  citationPage: "第 {p} 頁",
  feedbackUp: "這則回答有幫助",
  feedbackDown: "這則回答沒幫助",
  feedbackThanks: "感謝你的回饋",
  errorGeneric: "系統忙線中，請稍後再試。",
  errorNetwork: "連線發生問題，請確認網路後再試一次。",
  errorAssistant: "助理暫時無法回答，請稍後再試一次。",
  roleYou: "你",
  presenceOnline: "線上立即回覆",
  presenceThinking: "正在思考…",
  presenceTyping: "正在輸入…",
  received: "已讀",
  thoughtActive: "思考中…",
  thoughtDone: "已思考 {s} 秒，共 {n} 個步驟",
  thoughtWarn: "已思考 {s} 秒，共 {n} 個步驟，證據不足",
  confidence: "信心",
  gapLogged: "已記錄為知識缺口，管理員可以補上答案",
  contactOpen: "請真人回覆我",
  contactLabel: "聯絡方式",
  contactPlaceholder: "Email、電話或其他聯絡方式",
  contactNoteLabel: "補充說明（選填）",
  contactPrivacy: "你的聯絡方式和這個問題會交給網站管理者，用來回覆你。",
  contactPrivacyLink: "隱私權政策",
  contactSend: "送出",
  contactCancel: "取消",
  contactInvalid: "請填寫能聯絡到你的方式。",
  contactFailed: "沒有送出，請稍後再試一次。",
  contactSent: "已送出，管理者會用你留下的方式聯絡你。",
  quickRepliesLabel: "選一個回覆",
  followUpsLabel: "接著可以問",
  resizeLabel: "拖曳調整視窗大小",
  sourcesOne: "1 個來源",
  sourcesMany: "{n} 個來源",
  stageUnderstand: "理解你的問題",
  stageSearch: "搜尋知識庫",
  stageRerank: "比對 {n} 段候選內容",
  stageRerankOne: "比對 {n} 段候選內容",
  stageCompose: "整理 {n} 份來源，組織回答",
  stageComposeOne: "整理 {n} 份來源，組織回答",
  stageDirect: "閒聊不需要查詢資料",
  stageRetry: "資料還不夠，換個說法再找一次",
  stageRetryDetail: "最高信心 {c}，低於門檻 {t}",
  stageAbstain: "證據不足，不想用猜的",
  stageAbstainDetail: "最高信心 {c}，低於門檻 {t}",
  stageWorking: "正在查詢資料",
  retry: "重試",
  stop: "停止回答",
  stopped: "已停止回答",
  newConversation: "開始新對話",
  errorBusy: "訊息送得太快了，請等一分鐘再試。",
  reasonsLabel: "哪裡沒幫上忙？（選填）",
  reasonIncorrect: "內容不正確",
  reasonIncomplete: "不夠完整",
  reasonOutdated: "資訊過期",
  reasonIrrelevant: "答非所問",
  sourceCount: "{n} 份來源",
  sourceCountOne: "{n} 份來源",
} as const;

export type MessageKey = keyof typeof zhTW;

const en: Partial<Record<MessageKey, string>> = {
  launcherOpen: "Open chat",
  launcherClose: "Collapse chat",
  panelLabel: "Chat window",
  logLabel: "Conversation history",
  botNameDefault: "Assistant",
  greetingDefault: "Hi, how can I help you today?",
  startersLabel: "You could ask",
  inputLabel: "Type your question",
  inputPlaceholder: "Type a message…",
  send: "Send",
  close: "Close",
  thinking: "Looking that up…",
  citationsLabel: "Sources",
  citationSnippet: "View excerpt",
  citationNumber: "Source {n}: {title}",
  citationPage: "p. {p}",
  feedbackUp: "This answer was helpful",
  feedbackDown: "This answer was not helpful",
  feedbackThanks: "Thanks for the feedback",
  errorGeneric: "Something went wrong. Please try again shortly.",
  errorNetwork: "Connection problem. Check your network and try again.",
  errorAssistant: "The assistant can't answer right now. Please try again later.",
  roleYou: "You",
  presenceOnline: "Online, usually replies instantly",
  presenceThinking: "Thinking…",
  presenceTyping: "Typing…",
  received: "Seen",
  thoughtActive: "Thinking…",
  thoughtDone: "Thought for {s}s · {n} steps",
  thoughtWarn: "Thought for {s}s · {n} steps, not enough evidence",
  confidence: "Confidence",
  gapLogged: "Logged as a knowledge gap so an admin can add the answer",
  contactOpen: "Ask a person to reply",
  contactLabel: "How to reach you",
  contactPlaceholder: "Email, phone or another way",
  contactNoteLabel: "Anything to add (optional)",
  contactPrivacy: "Your contact details and this question go to the site's owner, to reply to you.",
  contactPrivacyLink: "Privacy policy",
  contactSend: "Send",
  contactCancel: "Cancel",
  contactInvalid: "Enter a way to reach you.",
  contactFailed: "Not sent. Please try again shortly.",
  contactSent: "Sent. The site's owner can now reach you the way you gave.",
  quickRepliesLabel: "Pick a reply",
  followUpsLabel: "You could ask next",
  resizeLabel: "Drag to resize the window",
  sourcesOne: "1 source",
  sourcesMany: "{n} sources",
  stageUnderstand: "Understanding your question",
  stageSearch: "Searching the knowledge base",
  stageRerank: "Comparing {n} candidate passages",
  stageRerankOne: "Comparing {n} candidate passage",
  stageCompose: "Drafting from {n} sources",
  stageComposeOne: "Drafting from {n} source",
  stageDirect: "Small talk, no search needed",
  stageRetry: "Not enough yet, searching again",
  stageRetryDetail: "Best match {c}, below threshold {t}",
  stageAbstain: "Not enough evidence to answer",
  stageAbstainDetail: "Best match {c}, below threshold {t}",
  stageWorking: "Looking that up",
  retry: "Retry",
  stop: "Stop answering",
  stopped: "Stopped",
  newConversation: "Start a new conversation",
  errorBusy: "Too many messages at once. Please wait a minute and try again.",
  reasonsLabel: "What went wrong? (optional)",
  reasonIncorrect: "Not correct",
  reasonIncomplete: "Incomplete",
  reasonOutdated: "Out of date",
  reasonIrrelevant: "Not what I asked",
  sourceCount: "{n} sources",
  sourceCountOne: "{n} source",
};

const DICTIONARIES: Record<Locale, Partial<Record<MessageKey, string>>> = {
  "zh-TW": zhTW,
  en,
};

export function isSupportedLocale(value: string): value is Locale {
  return value in DICTIONARIES;
}

export function resolveLocale(value: string | null | undefined): Locale {
  if (!value) return DEFAULT_LOCALE;
  if (isSupportedLocale(value)) return value;
  const base = value.split("-")[0]?.toLowerCase();
  if (base && isSupportedLocale(base)) return base;
  if (base === "zh") return "zh-TW";
  return DEFAULT_LOCALE;
}

export function translate(locale: Locale, key: MessageKey): string {
  return DICTIONARIES[locale]?.[key] ?? zhTW[key];
}

export function createTranslator(locale: Locale): (key: MessageKey) => string {
  return (key) => translate(locale, key);
}

export type Translator = ReturnType<typeof createTranslator>;

export function format(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) =>
    key in values ? String(values[key]) : match,
  );
}
