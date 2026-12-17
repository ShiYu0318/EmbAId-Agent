import { useEffect, useState } from "react";

import { useAuth } from "@/lib/auth/context";
import type { ChatProvider, EmbeddingProvider } from "@/lib/api/types";

interface ProviderOption<T> {
  id: T;
  /** Brand name; null means use the translated "other OpenAI-compatible service" label. */
  label: string | null;
  /** A model name to show as a placeholder. */
  example: string;
}

// Mirrors CHAT_PROVIDERS / EMBEDDING_PROVIDERS in apps/api/src/providers/registry.py.
export const CHAT_PROVIDER_OPTIONS: ProviderOption<ChatProvider>[] = [
  { id: "anthropic", label: "Anthropic", example: "claude-sonnet-5-5" },
  { id: "openai", label: "OpenAI", example: "gpt-5-mini" },
  { id: "ollama", label: "Ollama", example: "qwen3.5:4b" },
  { id: "openrouter", label: "OpenRouter", example: "anthropic/claude-sonnet-5" },
  { id: "groq", label: "Groq", example: "llama-3.3-70b-versatile" },
  { id: "gemini", label: "Google Gemini", example: "gemini-3.8-flash" },
  { id: "mistral", label: "Mistral AI", example: "mistral-small-latest" },
  { id: "deepseek", label: "DeepSeek", example: "deepseek-flash" },
  { id: "openai_compatible", label: null, example: "my-model" },
  { id: "azure_openai", label: "Azure OpenAI", example: "your-deployment-name" },
  { id: "bedrock", label: "AWS Bedrock", example: "anthropic.claude-sonnet-5" },
  { id: "vertex", label: "Google Vertex AI", example: "gemini-3.8-flash" },
];

export const EMBEDDING_PROVIDER_OPTIONS: ProviderOption<EmbeddingProvider>[] = [
  { id: "openai", label: "OpenAI", example: "text-embedding-3-small" },
  { id: "ollama", label: "Ollama", example: "nomic-embed-text" },
  { id: "gemini", label: "Google Gemini", example: "gemini-embedding-001" },
  { id: "openai_compatible", label: null, example: "my-embedding-model" },
  { id: "azure_openai", label: "Azure OpenAI", example: "your-embedding-deployment" },
  { id: "bedrock", label: "AWS Bedrock", example: "amazon.titan-embed-text-v2:0" },
  { id: "vertex", label: "Google Vertex AI", example: "text-embedding-005" },
];

export interface ApiHealth {
  search_backend?: string;
  /** Which providers have the keys and addresses they need. */
  providers?: Record<string, boolean>;
  /** Startup check of EMBEDDING_DIMENSIONS against the real embedding model. */
  embeddings?: {
    status: "pending" | "ok" | "mismatch" | "unavailable";
    configured_dimensions?: number;
    actual_dimensions?: number;
    model?: string;
  };
}

/** The signed-in system status report, or null while loading or unreachable. */
export function useApiHealth(): ApiHealth | null {
  const { api } = useAuth();
  const [health, setHealth] = useState<ApiHealth | null>(null);
  useEffect(() => {
    let active = true;
    api.system
      .status()
      .then((body) => {
        if (active) setHealth(body);
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [api]);
  return health;
}
