"""SDK snippets kept in one place so the README and tests match."""

OPENAI_PYTHON = '''\
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:4000/v1"),
    api_key=os.environ.get("OPENAI_API_KEY", "local"),
)

response = client.chat.completions.create(
    model="local-llm",
    messages=[{"role": "user", "content": "Hello"}],
)
print(response.choices[0].message.content)
'''

OPENAI_JAVASCRIPT = '''\
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: process.env.OPENAI_BASE_URL ?? "http://127.0.0.1:4000/v1",
  apiKey: process.env.OPENAI_API_KEY ?? "local",
});

const response = await client.chat.completions.create({
  model: "local-llm",
  messages: [{ role: "user", content: "Hello" }],
});
console.log(response.choices[0].message.content);
'''

VERCEL_AI_SDK = '''\
import { createOpenAICompatible } from "@ai-sdk/openai-compatible";
import { generateText } from "ai";

const local = createOpenAICompatible({
  name: "local-ai-stack",
  baseURL: process.env.OPENAI_BASE_URL ?? "http://127.0.0.1:4000/v1",
  apiKey: process.env.OPENAI_API_KEY ?? "local",
  includeUsage: true,
});

const { text } = await generateText({
  model: local("local-llm"),
  prompt: "Hello",
});
console.log(text);
'''

LANGCHAIN = '''\
import os
from langchain_openai import ChatOpenAI

llm = ChatOpenAI(
    model="local-llm",
    base_url=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:4000/v1"),
    api_key=os.environ.get("OPENAI_API_KEY", "local"),
    stream_usage=True,
)
'''

SNIPPETS = {
    "openai-python": OPENAI_PYTHON,
    "openai-javascript": OPENAI_JAVASCRIPT,
    "vercel-ai-sdk": VERCEL_AI_SDK,
    "langchain": LANGCHAIN,
}
