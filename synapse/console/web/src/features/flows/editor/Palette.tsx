import { EmptyState, ErrorState, Icon, SkeletonRows } from '@/ui';
import { kindOf } from '../canvas';
import { messages } from '../messages';
import { useCatalogue } from '../queries';
import './Palette.css';

/** Step types from the catalogue as buttons. The parent hides it when the flow is read only. */
export function Palette({ onAdd }: { readonly onAdd: (type: string) => void }) {
  const query = useCatalogue();
  const text = messages.editor.palette;
  let body;
  if (query.isError) {
    body = <ErrorState title={text.error.title} onRetry={() => { void query.refetch(); }}>{text.error.body}</ErrorState>;
  } else if (!query.data) {
    body = <SkeletonRows label={text.loading} />;
  } else if (query.data.stepTypes.length === 0) {
    body = <EmptyState title={text.empty.title}>{text.empty.body}</EmptyState>;
  } else {
    body = (
      <ul className="flows-palette-list">
        {query.data.stepTypes.map((t) => (
          <li key={t.type}>
            <button type="button" className={`flows-palette-item flows-canvas-kind-${kindOf(t.type).group}`} aria-label={text.add(t.type)} onClick={() => { onAdd(t.type); }}>
              <Icon name={kindOf(t.type).icon} />
              {t.type}
            </button>
          </li>
        ))}
      </ul>
    );
  }
  return (
    <aside className="flows-palette" aria-label={text.label}>
      <h2 className="flows-palette-title">{text.title}</h2>
      {body}
    </aside>
  );
}
