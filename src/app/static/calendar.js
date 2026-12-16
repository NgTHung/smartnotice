// Fold UTF-8 content lines without splitting a code point.
function fold(line) {
  const encoder = new TextEncoder();
  let result = '', count = 0;
  for (const character of line) {
    const size = encoder.encode(character).length;
    if (count + size > 75) {
      result += '\r\n ';
      count = 1;
    }
    result += character;
    count += size;
  }
  return result;
}

export function downloadCalendar(task) {
  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z');
  const title = task.action.replace(/[\\,;]/g, '\\$&').replace(/\r\n?|\n/g, '\\n');
  const lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//SmartNotice//EN',
    'BEGIN:VEVENT', 'UID:' + task.id + '@smartnotice.invalid', 'SEQUENCE:' + task.version,
    'DTSTAMP:' + stamp, 'DTSTART;VALUE=DATE:' + task.due.replaceAll('-', ''),
    'SUMMARY:' + title, 'END:VEVENT', 'END:VCALENDAR', ''];
  const blob = new Blob([lines.map(fold).join('\r\n')], {type: 'text/calendar;charset=utf-8'});
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = 'smartnotice.ics';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
