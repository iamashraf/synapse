import { EmptyState, useRouter } from '@/ui';

/** Placeholder for a route whose feature has not been built yet. Each feature replaces its own route line. */
export default function NotBuilt() {
  const { path } = useRouter();
  return (
    <EmptyState title="This screen is not built yet">
      The route <span className="mono">{path}</span> is registered and guarded. Its feature will replace this page.
    </EmptyState>
  );
}
