/**
 * Returns the click handler for an example question, which closes its menu and
 * sends the question.
 * @param query - Example question.
 * @param onSend - Sends the question.
 * @param closeMenu - Closes the menu the question is in.
 * @returns Click handler.
 */
export function getOnSelect(
  query: string,
  onSend: (query: string) => void,
  closeMenu: () => void
): () => void {
  return (): void => {
    closeMenu();
    onSend(query);
  };
}
