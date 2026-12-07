import React, { useEffect, useId, useRef, useState } from "react";

/**
 * Menu dropdown nhẹ, hỗ trợ Escape, click bên ngoài và khôi phục focus.
 */
const Menu = ({ trigger, align = "right", widthClass = "w-60", label = "Menu", children }) => {
  const [open, setOpen] = useState(false);
  const menuId = useId();
  const rootRef = useRef(null);
  const triggerRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const handlePointerDown = (event) => {
      if (rootRef.current && !rootRef.current.contains(event.target)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const close = () => setOpen(false);

  return (
    <div ref={rootRef} className="relative">
      {trigger({
        ref: triggerRef,
        open,
        toggle: () => setOpen((v) => !v),
        "aria-haspopup": "menu",
        "aria-expanded": open,
        "aria-controls": open ? menuId : undefined,
        "aria-label": label,
      })}
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={label}
          className={`fixed inset-x-4 top-16 z-40 rounded-xl border border-border bg-surface p-1.5 text-ink shadow-md sm:absolute sm:inset-x-auto sm:top-full sm:mt-2 ${align === "right" ? "sm:right-0" : "sm:left-0"} ${widthClass}`}
        >
          {typeof children === "function" ? children({ close }) : children}
        </div>
      )}
    </div>
  );
};

export default Menu;
