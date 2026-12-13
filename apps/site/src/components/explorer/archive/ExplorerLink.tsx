import type {ReactNode} from 'react';

type Field = 'key' | 'hearing' | 'committee' | 'person' | 'witness' | 'org' | 'member' | 'subject';
type Tab = 'documents' | 'hearings' | 'committees' | 'witnesses' | 'organizations' | 'members' | 'subjects' | 'accountability';

export function ExplorerLink({tab, field, value, onOpen, children, className, title}: {
  tab: Tab;
  field: Field;
  value: string;
  onOpen?: (value: string) => void;
  children: ReactNode;
  className?: string;
  title?: string;
}) {
  const href = '?' + new URLSearchParams({tab, [field]:value});
  return <a href={href} className={className} title={title} onClick={event => {
    if (!onOpen || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onOpen(value);
  }}>{children}</a>;
}
