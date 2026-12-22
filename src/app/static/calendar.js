import {download} from './api.js';

// The server writes the iCalendar text so downloads and subscriptions match.
export async function downloadCalendar(task) {
  const blob = await download('events/' + task.id + '/calendar');
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = 'smartnotice.ics';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function feedLinks(path) {
  const http = location.origin + path;
  return {http, webcal: http.replace(/^https?:/, 'webcal:')};
}
