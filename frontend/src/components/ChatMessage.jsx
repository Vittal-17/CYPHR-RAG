import React, { memo, useMemo } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { AlertTriangle, Check, Copy } from 'lucide-react';
import clsx from 'clsx';
import CyphrMark from './ui/CyphrMark';
import SourceList from './SourceList';
import { splitSources } from '../lib/citations';

/**
 * One turn in the conversation.
 *
 * The user's turn is a compact right-aligned card; the assistant's answer is
 * set as running text rather than being boxed, so long answers read like a
 * document instead of a stack of panels. Validated citations render as source chips.
 *
 * Copy reports the message index back to the thread instead of taking a bound
 * handler: that keeps every prop stable, so `memo` holds and typing in the
 * composer does not re-parse every answer in the conversation.
 */
const ChatMessage = ({ index = 0, role, content, citations, error = false, copied = false, onCopy }) => {
  const isUser = role === 'user';
  // A failed turn arrives as metadata ({code, retryable}) once the answer was a
  // rejected completion rather than genuine evidence abstention; older callers
  // still pass a plain boolean.
  const failure = error ? (typeof error === 'object' ? error : {}) : null;
  const structured = Array.isArray(citations);
  const { body, sources } = useMemo(() => {
    if (isUser) return { body: content, sources: [] };
    if (structured) return { body: content, sources: citations };
    return splitSources(content);
  }, [citations, content, isUser, structured]);

  if (isUser) {
    return (
      <article className="flex animate-rise-sm justify-end" aria-label="Your message">
        <div className="relative max-w-[85%] rounded-lg rounded-tr-xs border border-accent/25 bg-surface-3/90 px-3.5 py-2.5 text-body text-ink shadow-subtle sm:max-w-[80%]">
          <p className="whitespace-pre-wrap break-words">{content}</p>
        </div>
      </article>
    );
  }

  return (
    <article className="group/message animate-rise-sm" aria-label="CYPHR response">
      <header className="mb-2 flex items-center gap-2">
        <CyphrMark size={17} />
        <span className="eyebrow">CYPHR</span>
        {failure && (
          <span className="chip border-danger/30 bg-danger/10 py-0.5 text-label text-danger">
            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
            {failure.code === 'provider_refusal'
              ? 'Answer withheld'
              : failure.code === 'invalid_output' ? 'Answer failed validation' : 'Failed'}
          </span>
        )}
      </header>

      <div className={clsx('md', failure && 'text-ink-dim')}>
        {/* Model output can contain URLs assembled from private context. */}
        {structured
          ? <p className="whitespace-pre-wrap break-words">{body}</p>
          : <ReactMarkdown remarkPlugins={[remarkGfm]} disallowedElements={['img']}>{body}</ReactMarkdown>}
      </div>

      {failure?.retryable && (
        <p className="mt-2 text-label text-ink-faint">
          The reply did not pass validation, so it was not shown. Ask again to retry.
        </p>
      )}

      <SourceList sources={sources} />

      {!failure && (
        <div className="mt-2 flex items-center gap-1">
          <button
            type="button"
            onClick={() => onCopy?.(index, content)}
            className={clsx(
              'inline-flex items-center gap-1.5 rounded-sm px-1.5 py-1 text-label font-medium transition-all duration-fast ease-standard',
              'text-ink-faint hover:bg-surface-3 hover:text-ink',
              'opacity-0 focus-visible:opacity-100 group-hover/message:opacity-100 [@media(hover:none)]:opacity-100',
              copied && 'text-accent opacity-100'
            )}
            aria-label={copied ? 'Response copied' : 'Copy response'}
          >
            {copied ? <Check className="h-3 w-3" aria-hidden="true" /> : <Copy className="h-3 w-3" aria-hidden="true" />}
            {copied ? 'Copied' : 'Copy'}
          </button>
        </div>
      )}
    </article>
  );
};

export default memo(ChatMessage);
