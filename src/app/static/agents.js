import { request } from './api.js';
import { storageTerms } from './auth.js';
import { btn, el, show } from './ui.js';
import { esc, timestamp } from './model.js';

function pairingSteps(code) {
  return `<p>Mã ghép nối: <strong class="pairingCode">${esc(code)}</strong></p>
    <small>Mã dùng được một lần trong mười phút. Trên máy tính đọc thư, chạy lần lượt:</small>
    <pre>uv run smartnotice agent pair ${esc(location.origin)}
uv run smartnotice agent connect folder &lt;thư-mục&gt;
uv run smartnotice agent run</pre>
    <small>Dùng <code>connect gmail --label &lt;nhãn&gt;</code> thay cho thư mục để đọc một nhãn Gmail.</small>`;
}

function computerRow({id, name, last_upload}) {
  return `<li class="spread"><div><b>${esc(name)}</b><br><small>${last_upload
    ? 'Gửi thư gần nhất ' + timestamp(last_upload) : 'Chưa gửi thư'}</small></div>
    ${btn('revoke:' + esc(id), 'Ngắt kết nối', 'trash', 'Ngắt kết nối ' + name)}</li>`;
}

// Manage the computers that upload mail to this account. `run` reports errors in the dialog.
export async function mailAgents(run, service) {
  let computers = await request('agents');

  // These buttons act inside the dialog, so the page's own click handler must not see them.
  const on = (action, act) => {
    for (const button of document.querySelectorAll(`dialog [data-act^="${action}"]`))
      button.onclick = event => {
        event.stopPropagation();
        el('dialog .alert').textContent = '';
        act(button.dataset.act.split(':')[1]);
      };
  };

  function newCode() {
    let code, outdated;
    run(async () => {
      try {
        ({code} = await request('agents/pairing-codes', 'POST'));
      } catch (error) {
        if (error.code === 'terms_outdated') outdated = true;
        else if (error.code === 'conflict') throw Object.assign(error, {code:'agents_full'});
        else throw error;
      }
    }, () => outdated ? showTerms() : showComputers(pairingSteps(code)));
  }

  function showTerms() {
    show('Điều khoản lưu dữ liệu đã thay đổi', `<div class="stack">${storageTerms}
      <p class="alert" role="alert"></p>
      <div class="actions">${btn('acceptTerms', 'Đồng ý và tạo mã', 'primary')}${btn('close', 'Hủy', 'box')}</div></div>`);
    on('acceptTerms', () => run(async () => {
      await request('workspace', 'PUT', {terms_version: service.terms_version});
    }, newCode));
  }

  function showComputers(pairing = '') {
    show('Kết nối email', `<div class="stack">
      <p>Một chương trình trên máy tính của bạn đọc thư, lọc thông tin cá nhân rồi gửi phần văn bản còn lại đến lịch này.</p>
      <div class="actions">${btn('newCode', 'Tạo mã ghép nối', 'primary')}${btn('reloadAgents', 'Làm mới danh sách', 'box')}</div>
      <div class="stack" role="status">${pairing}</div>
      <h3>Máy tính đã kết nối</h3>
      ${computers.length ? '<ul class="computers stack">' + computers.map(computerRow).join('') + '</ul>'
        : '<p class="hint">Chưa có máy tính nào.</p>'}
      <p class="alert" role="alert"></p></div>`);
    on('newCode', newCode);
    on('reloadAgents', () => {
      const before = computers.length;
      run(async () => { computers = await request('agents'); },
        () => showComputers(computers.length > before ? '' : pairing));
    });
    on('revoke', id => {
      const {name} = computers.find(computer => computer.id === id);
      if (!confirm(`Ngắt kết nối ${name}? Máy này sẽ không gửi thư được nữa. Các việc đã nhập vẫn được giữ lại.`)) return;
      run(async () => {
        await request('agents/' + encodeURIComponent(id), 'DELETE');
        computers = computers.filter(computer => computer.id !== id);
      }, () => showComputers(pairing));
    });
  }

  showComputers();
}
