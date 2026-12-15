import { GoogleGenAI } from '@google/genai';
import Groq from 'groq-sdk';
import {
    errorResponse,
    enforceTextLimit,
    jsonResponse,
    readJsonBody,
    safeErrorDetail,
    MAX_SUMMARY_TEXT_CHARS,
} from './_aiGuards';
import { AI_RATE_LIMITS, enforceRateLimit } from './_rateLimit';

// History summaries use the owner's chosen Gemma order (#76).
const SUMMARY_MODELS = ['gemma-4-31b-it', 'gemma-4-26b-a4b-it', 'gemini-2.5-flash-lite'];

export const handler = async (event: any) => {
    if (event.httpMethod !== 'POST') {
        return errorResponse(405, '허용되지 않은 메서드입니다.');
    }

    // #111: 익명 사용량 보호 — 요약은 비용이 큰 일회성 호출이라 한도를 더 타이트히 둔다.
    const limited = enforceRateLimit(event, AI_RATE_LIMITS.summarize);
    if (limited) return limited;

    const userApiKey = event.headers['x-user-api-key'];
    const apiKey = userApiKey || process.env.GEMINI_API_KEY || process.env.API_KEY;
    const groqApiKey = process.env.GROQ_API_KEY;
    if (!apiKey && !groqApiKey) {
        return errorResponse(500, 'API 키가 설정되지 않았습니다.');
    }

    const parsedBody = readJsonBody(event);
    if (parsedBody.ok === false) return parsedBody.response;
    const body = parsedBody.body;

    const historyText = typeof body.history === 'string' ? body.history : '';
    const lang = typeof body.lang === 'string' ? body.lang : 'ko';

    if (!historyText) {
        return errorResponse(400, 'History text is required');
    }

    const oversize = enforceTextLimit(historyText, MAX_SUMMARY_TEXT_CHARS, 'history');
    if (oversize) return oversize;

    const prompt = `
      Please analyze and summarize the following conversation.
      Provide the result in the language: ${lang === 'ko' ? 'Korean' : 'English'}.
      
      Format your response exactly as follows:
      ## 📝 Summary
      (3 bullet points summarizing the main content)
      
      ## 💡 Key Topics
      (List of important terms or topics mentioned)
      
      Conversation:
      ${historyText}
    `;

    let lastDetail = '';

    for (const model of apiKey ? SUMMARY_MODELS : []) {
        try {
            const ai = new GoogleGenAI({
                apiKey,
                httpOptions: { timeout: model === 'gemma-4-31b-it' ? 10_000 : 11_000, retryOptions: { attempts: 1 } },
            });
            // Current SDK API (@google/genai 2.x). The legacy Gemini 1.x
            // model-factory call shape is intentionally gone (#36).
            const response = await ai.models.generateContent({
                model,
                contents: [{ role: 'user', parts: [{ text: prompt }] }],
            });

            const resultText = response.text?.trim() || '';
            if (!resultText) {
                throw new Error(`${model} returned an empty summary`);
            }

            return jsonResponse(200, { summary: resultText });
        } catch (error) {
            lastDetail = safeErrorDetail(error);
            console.error(`summarize: ${model} failed:`, lastDetail);
        }
    }

    if (groqApiKey) {
        const groq = new Groq({ apiKey: groqApiKey });
        for (const model of ['openai/gpt-oss-20b', 'openai/gpt-oss-120b']) {
            try {
                const request: any = {
                    model,
                    messages: [{ role: 'user', content: prompt }],
                    temperature: 0.1,
                    max_tokens: 1600,
                    reasoning_effort: 'low',
                    reasoning_format: 'hidden',
                };
                const response = await groq.chat.completions.create(request);
                const summary = response.choices?.[0]?.message?.content?.trim() || '';
                if (!summary) throw new Error('empty summary');
                return jsonResponse(200, { summary });
            } catch (error) {
                lastDetail = safeErrorDetail(error);
                console.error(`summarize: Groq ${model} failed:`, lastDetail);
            }
        }
    }
    return errorResponse(502, '요약에 실패했습니다.', lastDetail ? { detail: lastDetail } : undefined);
};

