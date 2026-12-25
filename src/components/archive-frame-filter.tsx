export type ArchiveFrameRange = { minimum: string; maximum: string };

export const defaultFrameRange: ArchiveFrameRange = { minimum: "25", maximum: "350" };

export function frameBounds(range: ArchiveFrameRange) {
  return {
    minimum: Math.max(5, Math.ceil(Number(range.minimum) || 5)),
    maximum: range.maximum === "" ? Infinity : Math.floor(Number(range.maximum)),
  };
}

export function ArchiveFrameFilter({ range, onChange }: {
  range: ArchiveFrameRange;
  onChange: (range: ArchiveFrameRange) => void;
}) {
  const { minimum, maximum } = frameBounds(range);
  return <>
    <label className="archive-frame-bound">Minimum frames<input type="number" min="5" step="1" placeholder="5" value={range.minimum}
      onChange={event => onChange({ ...range, minimum: event.target.value })} /></label>
    <label className="archive-frame-bound">Maximum frames<input type="number" min={minimum} step="1" placeholder="No limit" value={range.maximum}
      aria-invalid={maximum < minimum} onChange={event => onChange({ ...range, maximum: event.target.value })} /></label>
    {maximum < minimum && <span role="status">Maximum frames must be at least {minimum}.</span>}
  </>;
}
