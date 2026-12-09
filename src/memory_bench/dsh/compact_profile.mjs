// A session-end summarizer using DSH's public extension point. The native engine
// still owns range selection, shrink validation, checkpoint commits, and events.
import { appendFileSync } from 'node:fs';

const CHECKPOINT_RESERVE_TOKENS = 128;
const CHARACTERS_PER_AVAILABLE_TOKEN = 1.8;
const MAX_SUMMARY_CHARACTERS = 1800;
const MIN_SUMMARY_CHARACTERS = 32;
const MAX_SUMMARY_ATTEMPTS = 3;
const RETRY_CHARACTER_RATIO = 0.7;

export const name = 'amb-session-end-compaction';
export const inject = ['loader'];

export async function apply(ctx, config) {
  // Use the profile loader so this also resolves inside the SDK's bundled runtime.
  const { BasicCompactionEngine } = await ctx.loader.import('@deepseek-ai/dsh-compaction-basic');
  const { BlockAssembler, LlmError } = await ctx.loader.import('@deepseek-ai/dsh-llm');
  class SessionEndCompaction extends BasicCompactionEngine {
    constructor(ctx, config) {
      const { summaryTracePath, ...nativeConfig } = config;
      super(ctx, nativeConfig);
      this.summaryTracePath = summaryTracePath;
    }

    async summarize(input, agent, signal) {
      const provider = this.config.summarizationProvider;
      const model = this.config.summarizationModel;
      const inputTokens = input.messages.filter(message => message.role !== 'system')
        .reduce((total, message) => total + this.ctx.tokenMeter.estimateMessage(message), 0);
      // This is a conservative character target, not a token guarantee. DSH's
      // native framed-token shrink check remains the final acceptance criterion.
      let characterLimit = Math.max(MIN_SUMMARY_CHARACTERS, Math.min(MAX_SUMMARY_CHARACTERS,
        Math.floor((inputTokens - CHECKPOINT_RESERVE_TOKENS) * CHARACTERS_PER_AVAILABLE_TOKEN)));
      for (let attempt = 1; attempt <= MAX_SUMMARY_ATTEMPTS; attempt += 1) {
        signal?.throwIfAborted();
        const instruction = 'Summarize the preceding conversation as compact session memory. '
          + `Use at most ${characterLimit} characters, including spaces. `
          + 'Keep the most relevant facts, decisions, instructions, outcomes, and unfinished work '
          + 'needed in a later session. Preserve important identifiers and exact values. '
          + 'Do not invent facts or perform the task. Use plain text, without headings or a preamble. '
          + 'Do not call tools. Output only the summary.';
        const options = {
          provider, model, maxTokens: this.config.maxTokens, sessionId: agent.session.id,
          purpose: 'compaction', signal, toolHistory: agent.session.toolHistory(),
          ...(input.tools === undefined ? {} : { tools: [...input.tools] }),
          messages: [...input.messages, { role: 'user', content: [{ type: 'text', text: instruction }] }],
        };
        const assembler = new BlockAssembler();
        for await (const chunk of this.ctx.llm.stream(options)) assembler.push(chunk);
        const rawOutput = assembler.blocks();
        const summary = rawOutput.filter(block => block.type === 'text');
        const estimatedSummaryTokens = this.ctx.tokenMeter.estimateMessage({ role: 'user', content: summary });
        appendFileSync(this.summaryTracePath, JSON.stringify({
          profile: 'session-end-v1', attempt, provider, model, instruction,
          inputTokens, characterLimit, maxTokens: this.config.maxTokens,
          estimatedSummaryTokens, finish: assembler.finish, usage: assembler.usage, rawOutput,
        }) + '\n');
        if (assembler.finish.kind === 'error' || assembler.finish.kind === 'aborted') {
          throw LlmError.fromFailure(assembler.finish.failure);
        }
        if (assembler.finish.kind === 'max-tokens') {
          throw new Error('Session-end summary was truncated at its token cap');
        }
        if (rawOutput.some(block => block.type === 'image')) {
          throw new Error('Session-end summary must be text');
        }
        if (summary.some(block => block.text.trim())
            && estimatedSummaryTokens + CHECKPOINT_RESERVE_TOKENS < inputTokens) {
          return { summary, rawOutput, llmStreamCall: true, provider, model,
            maxTokens: this.config.maxTokens,
            ...(assembler.usage === undefined ? {} : { usage: assembler.usage }) };
        }
        characterLimit = Math.max(MIN_SUMMARY_CHARACTERS, Math.floor(characterLimit * RETRY_CHARACTER_RATIO));
      }
      throw new Error('Session-end summarizer did not produce a nonempty summary within its length budget');
    }
  }
  await ctx.plugin(SessionEndCompaction, config);
}
