import { createContext, useContext } from "react";
import { createPortal } from "react-dom";

/** The header element the page title is shown in (provided by App.jsx). */
export const PageTitleSlot = createContext(null);

/** The frame of every page: its title goes into the app header, and its
 * content gets exactly the height below it, so the page itself stays still.
 * A `<Card fill>` inside takes the height that is left and scrolls only its
 * data. Content that cannot fit (long forms, small screens) scrolls here,
 * below the header.
 * `back`: a link shown under the title. `actions`: buttons next to it. */
export default function PageLayout({ title, description, back, actions, children }) {
  const slot = useContext(PageTitleSlot);
  return (
    <>
      {slot && createPortal(
        <>
          <div className="min-w-0 flex-1">
            <h2 className="text-lg leading-6 font-bold text-plum tracking-tight truncate">{title}</h2>
            {back}
            {description && <p className="hidden sm:block text-xs text-muted truncate">{description}</p>}
          </div>
          {actions}
        </>,
        slot,
      )}
      {/* `relative` keeps hidden (sr-only) text from stretching the document. */}
      <div className="relative h-full overflow-y-auto">
        {/* `after` is the bottom margin: it also counts when the content is
            taller than the page, where bottom padding would not. */}
        <div className="h-full max-w-[1440px] mx-auto px-4 sm:px-6 pt-5 flex flex-col gap-4 after:content-[''] after:shrink-0 after:h-1">
          {children}
        </div>
      </div>
    </>
  );
}
