// Shared CLI parsing for two admin recovery operations (number values absent).
export function restoreOptions(args) {
  let origin = 'https://auth.padiem.net', file = null, apply = false, fullPitr = false;
  for (let index = 0; index < args.length; index++) {
    if (args[index] === '--file') file = args[++index] || null;
    else if (args[index] === '--origin') origin = args[++index] || '';
    else if (args[index] === '--apply') apply = true;
    else if (args[index] === '--pitr') fullPitr = true;
    else throw new Error('invalid_arguments');
  }
  if (!file) throw new Error('bookmark_file_required');
  return { origin, file, apply, fullPitr };
}
