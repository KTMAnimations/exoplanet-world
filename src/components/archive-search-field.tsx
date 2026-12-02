import { Search } from "lucide-react";
import type { InputHTMLAttributes } from "react";

export function ArchiveSearchField({ label = "Planet or host star", placeholder = "Planet or host star, e.g. HAT-P-32", ...input }: {
  label?: string;
} & Pick<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange" | "required" | "maxLength" | "placeholder">) {
  return <label className="archive-search">
    <Search size={16} aria-hidden="true" />
    <span className="sr-only">{label}</span>
    <input {...input} type="search" placeholder={placeholder} />
  </label>;
}
