import { fmt, iso, localDate, pad, todayInVietnam } from './model.js';
import { icon } from './ui.js';

function wheel(container, label, min, max, initial, changed) {
  const column = document.createElement('div');
  column.innerHTML = `<b>${label}</b><div class="wheel" tabindex="0" role="spinbutton"
    aria-label="${label}" aria-valuemin="${min}"></div>`;
  container.append(column);
  const list = column.lastElementChild;
  let step, active, drag;
  const clamp = (n) => Math.max(min, Math.min(max, n));
  const value = () => clamp(min + Math.round(list.scrollTop / step));
  function update() {
    const next = value();
    if (next === active || !list.clientHeight) return;
    list.children[active - min]?.classList.remove('selected');
    active = next;
    list.children[next - min].classList.add('selected');
    list.setAttribute('aria-valuenow', next);
    changed?.();
  }
  function select(n) {
    list.scrollTop = (clamp(n) - min) * step;
    update();
  }
  function fill(limit, selected) {
    max = limit;
    list.setAttribute('aria-valuemax', max);
    list.innerHTML = Array.from({ length: max - min + 1 }, (_, i) =>
      `<span aria-hidden="true">${pad(min + i)}</span>`
    ).join('');
    step = list.firstElementChild.getBoundingClientRect().height;
    active = undefined;
    select(selected);
  }
  fill(max, initial);
  list.onscroll = update;
  list.onkeydown = (event) => {
    const n = value();
    const keys = { ArrowUp: n - 1, ArrowDown: n + 1, Home: min, End: max, PageUp: n - 5, PageDown: n + 5 };
    if (!Object.hasOwn(keys, event.key)) return;
    event.preventDefault();
    select(keys[event.key]);
  };
  list.onpointerdown = (event) => {
    if (event.pointerType !== 'mouse' || event.button !== 0) return;
    drag = { y: event.clientY, top: list.scrollTop, target: event.target };
    list.setPointerCapture(event.pointerId);
    list.classList.add('dragging');
  };
  list.onpointermove = (event) => {
    if (drag) list.scrollTop = drag.top + drag.y - event.clientY;
  };
  list.onpointerup = (event) => {
    if (drag && Math.abs(event.clientY - drag.y) < 4 && drag.target.tagName === 'SPAN')
      select(Number(drag.target.textContent));
  };
  list.onlostpointercapture = () => {
    if (!drag) return;
    drag = null;
    list.classList.remove('dragging');
    select(value());
  };
  list.onclick = (event) => {
    if (event.target.tagName === 'SPAN') select(Number(event.target.textContent));
  };
  return {
    value,
    limit(n) {
      if (n !== max) fill(n, Math.min(n, value()));
    },
  };
}

function pick(input, title) {
  const date = input.type === 'date';
  const today = todayInVietnam();
  const picker = document.createElement('dialog');
  picker.className = 'wheelPicker';
  picker.setAttribute('aria-labelledby', 'wheelTitle');
  picker.innerHTML = `<form method="dialog">
    <div class="spread"><h3 id="wheelTitle"></h3><button type="button" class="link">Hủy</button></div>
    <div class="wheels"></div>
    <div class="actions">
      ${!date && !input.required && input.value ? '<button type="button" class="trash">Xóa giờ</button>' : ''}
      <button class="primary">Xong</button>
    </div>
  </form>`;
  picker.querySelector('h3').textContent = title;
  document.body.append(picker);
  picker.onclose = () => picker.remove();
  picker.querySelector('.link').onclick = () => picker.close();
  picker.showModal();
  const columns = picker.querySelector('.wheels');
  let read;
  if (date) {
    const lastYear = today.getFullYear();
    const start = localDate(input.value || (input.name === 'until' && input.min) || iso(today));
    const year = Math.max(1900, Math.min(lastYear, start.getFullYear()));
    if (year !== start.getFullYear()) {
      const hint = document.createElement('p');
      hint.className = 'hint';
      hint.textContent = `Ngày hiện có nằm ngoài khoảng 1900–${lastYear}. Chọn Hủy để giữ nguyên.`;
      columns.before(hint);
    }
    const days = (y, m) => new Date(y, m, 0).getDate();
    const day = wheel(columns, 'Ngày', 1, days(year, start.getMonth() + 1), start.getDate());
    let month, years;
    const syncDays = () => {
      if (years) day.limit(days(years.value(), month.value()));
    };
    month = wheel(columns, 'Tháng', 1, 12, start.getMonth() + 1, syncDays);
    years = wheel(columns, 'Năm', 1900, lastYear, year, syncDays);
    read = () => {
      syncDays();
      return `${years.value()}-${pad(month.value())}-${pad(day.value())}`;
    };
  } else {
    const [h, m] = (input.value || '00:00').split(':').map(Number);
    const hour = wheel(columns, 'Giờ', 0, 23, h);
    const minute = wheel(columns, 'Phút', 0, 59, m);
    read = () => pad(hour.value()) + ':' + pad(minute.value());
  }
  function commit(value) {
    input.value = value;
    picker.close();
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
  const clear = picker.querySelector('.trash');
  if (clear) clear.onclick = () => commit('');
  picker.querySelector('form').onsubmit = (event) => {
    event.preventDefault();
    commit(read());
  };
  columns.querySelector('.wheel').focus({ preventScroll: true });
}

export function bindPickers(form) {
  const fields = form.querySelectorAll('input[type=date], input[type=time]');
  const refresh = Array.from(fields, (input) => {
    const date = input.type === 'date';
    const label = input.closest('label');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'input pickerField';
    button.setAttribute('aria-haspopup', 'dialog');
    button.innerHTML = '<span></span>' + icon(date ? 'calendar' : 'clock');
    input.hidden = true;
    label.before(input);
    label.append(button);
    const title = () => label.firstChild.textContent.trim();
    button.onclick = () => pick(input, input.name === 'date' ? 'Chọn ngày' : title());
    const error = form.querySelector('.alert');
    input.oninvalid = (event) => {
      event.preventDefault();
      if (form.querySelector(':invalid') !== input) return;
      if (input.validity.valueMissing) error.textContent = 'Vui lòng chọn ' + title().toLowerCase() + '.';
      else if (input.name === 'until' && input.validity.rangeUnderflow)
        error.textContent = 'Ngày cuối không được trước ngày đầu.';
      else if (date && (input.validity.rangeUnderflow || input.validity.rangeOverflow))
        error.textContent = `Vui lòng chọn năm từ 1900 đến ${todayInVietnam().getFullYear()}.`;
      else error.textContent = input.validationMessage;
      button.focus();
    };
    function sync() {
      const value = input.value;
      const text = value ? (date ? fmt(localDate(value)) : value) : date ? 'Chọn ngày' : 'Chọn giờ';
      button.firstChild.textContent = text;
      button.setAttribute('aria-label', title() + ' ' + text);
      button.classList.toggle('missing', !value);
      button.disabled = input.disabled;
    }
    input.addEventListener('input', () => {
      error.textContent = '';
      sync();
    });
    sync();
    return sync;
  });
  return () => refresh.forEach((sync) => sync());
}
