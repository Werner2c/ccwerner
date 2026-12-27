import { Drawer } from "@base-ui/react/drawer";
import { X } from "lucide-react";
import type { ReactNode } from "react";
import { clsx } from "clsx";

interface SheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: ReactNode;
  footer?: ReactNode;
  size?: "small" | "medium" | "large" | "wide";
  dismissible?: boolean;
  icon?: ReactNode;
}

/**
 * Bottom sheet built on Base UI Drawer. The Drawer primitive owns focus
 * management, swipe-to-dismiss, and accessible dialog semantics; our CSS owns
 * material, spacing and motion tokens.
 */
export function Sheet({
  open,
  onOpenChange,
  title,
  description,
  children,
  footer,
  size = "medium",
  dismissible = true,
  icon,
}: SheetProps) {
  return (
    <Drawer.Root
      open={open}
      onOpenChange={(next) => {
        if (!next && !dismissible) return;
        onOpenChange(next);
      }}
      swipeDirection="down"
      disablePointerDismissal={!dismissible}
    >
      <Drawer.Portal>
        <Drawer.Backdrop className="sheet-backdrop" />
        <Drawer.Viewport className="sheet-viewport">
          <Drawer.Popup className={clsx("sheet-popup", `sheet-${size}`)}>
            <div className="sheet-grabber" aria-hidden="true" />
            <Drawer.Content className="sheet-content">
              <header className={clsx("sheet-header", icon && "sheet-header-with-icon")}>
                {icon && <div className="sheet-icon">{icon}</div>}
                <div className="sheet-heading">
                  <Drawer.Title className="sheet-title">{title}</Drawer.Title>
                  {description && (
                    <Drawer.Description className="sheet-description">
                      {description}
                    </Drawer.Description>
                  )}
                </div>
              </header>
              <div className="sheet-body">{children}</div>
            </Drawer.Content>
            {footer && <footer className="sheet-footer">{footer}</footer>}
            {dismissible && (
              <button
                type="button"
                className="sheet-close"
                aria-label="关闭"
                onClick={() => onOpenChange(false)}
              >
                <X size={16} strokeWidth={2.2} />
              </button>
            )}
          </Drawer.Popup>
        </Drawer.Viewport>
      </Drawer.Portal>
    </Drawer.Root>
  );
}
