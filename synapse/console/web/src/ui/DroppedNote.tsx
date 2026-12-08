/** Under a list whose unreadable rows were dropped (`rowsOf` + `droppedOf`): says how many, so a gap is never silent. */
export function DroppedNote({ count }: { readonly count: number | undefined }) {
  if (!count) return null;
  return <p className="xs muted dropped">{count === 1 ? '1 entry could not be shown.' : `${String(count)} entries could not be shown.`}</p>;
}
