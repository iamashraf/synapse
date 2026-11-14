/** Saves the server's transcript. The page never builds a transcript: the blob comes from transport.download(). */
export function saveBlob(blob: Blob, name = 'synapse-bank-chat.txt'): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}
