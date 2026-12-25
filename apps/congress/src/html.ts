/** Escapes every value put into a template, so record text can never become markup. */
export class Html {
  readonly text: string;
  constructor(text: string) { this.text = text; }
  toString(): string { return this.text; }
}

type Value = Html | string | number | null | undefined | false | readonly Value[];

const ENTITY: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
export const escape = (text: string): string => text.replace(/[&<>"']/g, (c) => ENTITY[c]!);

function render(value: Value): string {
  if (value === null || value === undefined || value === false) return '';
  if (value instanceof Html) return value.text;
  if (Array.isArray(value)) return value.map(render).join('');
  return escape(String(value));
}

export function html(parts: TemplateStringsArray, ...values: Value[]): Html {
  return new Html(parts.reduce((out, part, i) => out + render(values[i - 1]) + part));
}

/** For text this site wrote itself, never for record text. */
export const raw = (text: string): Html => new Html(text);

/** JSON that is safe inside a <script> element. */
export const jsonScript = (id: string, data: unknown): Html =>
  raw(`<script type="application/json" id="${escape(id)}">${JSON.stringify(data).replace(/</g, '\\u003c')}</script>`);

/** Only web addresses become links. Anything else in a record is dropped. */
export function safeUrl(url: string | null | undefined): string | undefined {
  const trimmed = url?.trim();
  return trimmed && /^https?:\/\/[^\s]+$/i.test(trimmed) ? trimmed : undefined;
}
