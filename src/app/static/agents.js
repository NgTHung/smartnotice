import { request } from './api.js';
import { storageTerms } from './auth.js';
import { btn, dialog, el, show } from './ui.js';
import { esc, pad, timestamp } from './model.js';

function pairingSteps() {
  return `<details><summary>Hướng dẫn kết nối Gmail hoặc thư mục</summary>
    <div class="stack">
    <p>1. Trên máy đã cài SmartNotice, chạy lệnh sau rồi nhập mã ghép nối khi được hỏi.</p>
    <pre>uv run smartnotice agent pair ${esc(location.origin)}</pre>
    <p>2. Trong Gmail, tạo nhãn SmartNotice và bộ lọc gắn nhãn này cho thư từ trường. Bật xác minh hai bước và tạo
      <a href="https://support.google.com/accounts/answer/185833?hl=vi" target="_blank" rel="noopener">mật khẩu ứng dụng</a>.
      Chỉ nhập địa chỉ Gmail và mật khẩu ứng dụng trong cửa sổ lệnh trên máy của bạn.</p>
    <pre>uv run smartnotice agent connect gmail --label SmartNotice</pre>
    <p>Nếu dùng thư mục chứa tệp .eml, thay lệnh Gmail bằng lệnh sau với đường dẫn thư mục của bạn.</p>
    <pre>uv run smartnotice agent connect folder &lt;thư-mục&gt;</pre>
    <p>3. Xem trước để kiểm tra thông tin cá nhân còn sót lại.</p>
    <pre>uv run smartnotice agent preview</pre>
    <p>4. Chạy lệnh dưới đây. Chỉ nhập <code>yes</code> nếu đồng ý gửi cả thư mới sau này. Giữ chương trình chạy để tiếp tục nhận thư.</p>
    <pre>uv run smartnotice agent run</pre></div></details>`;
}

function computerRow({id, name, paired, last_upload}) {
  return `<li class="spread"><div><b>${esc(name)}</b><br><small>Ghép nối lúc ${timestamp(paired)}</small><br><small>${last_upload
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

  let timer, expires = 0, revision = 0;
  dialog.addEventListener('close', () => clearInterval(timer), {once:true});

  function countdown() {
    const seconds = Math.ceil((expires - Date.now()) / 1000);
    if (seconds > 0) el('#pairTime').textContent = pad(Math.floor(seconds / 60)) + ':' + pad(seconds % 60);
    else {
      expires = 0;
      el('#pairStatus').textContent = 'Mã đã hết hạn. Hãy tạo mã mới.';
    }
  }

  function newCode(acceptTerms = false) {
    let pairing, outdated;
    run(async () => {
      if (acceptTerms) await request('workspace', 'PUT', {terms_version: service.terms_version});
      try {
        pairing = await request('agents/pairing-codes', 'POST');
      } catch (error) {
        if (error.code === 'terms_outdated') outdated = true;
        else if (error.code === 'conflict') throw Object.assign(error, {code:'agents_full'});
        else throw error;
      }
    }, () => {
      if (outdated) return showTerms();
      if (acceptTerms) showComputers();
      revision++;
      expires = Date.now() + pairing.expires_in * 1000;
      el('#pairStatus').innerHTML = `Mã ghép nối: <strong class="pairingCode">${esc(pairing.code)}</strong>
        <br><small>Dùng một lần · Còn <span id="pairTime" role="timer"></span></small>`;
      countdown();
    });
  }

  function showTerms() {
    clearInterval(timer);
    expires = 0;
    revision++;
    show('Điều khoản lưu dữ liệu đã thay đổi', `<div class="stack">${storageTerms}
      <p class="alert" role="alert"></p>
      <div class="actions">${btn('acceptTerms', 'Đồng ý và tạo mã', 'primary')}${btn('close', 'Hủy', 'box')}</div></div>`);
    on('acceptTerms', () => newCode(true));
  }

  function updateList(next) {
    revision++;
    if (expires && next.some(item => !computers.some(old => old.id === item.id))) {
      expires = 0;
      el('#pairStatus').textContent = 'Đã kết nối máy tính.';
    }
    computers = next;
    el('#agentList').innerHTML = computers.length
      ? '<ul class="computers stack">' + computers.map(computerRow).join('') + '</ul>'
      : '<p class="hint">Chưa có máy tính nào.</p>';
    el('#agentRefresh').textContent = '';
    on('revoke', id => {
      const {name} = computers.find(computer => computer.id === id);
      if (!confirm(`Ngắt kết nối ${name}? Máy này sẽ không gửi thư được nữa. Các việc đã nhập vẫn được giữ lại.`)) return;
      run(async () => {
        await request('agents/' + encodeURIComponent(id), 'DELETE');
      }, () => updateList(computers.filter(computer => computer.id !== id)));
    });
  }

  function showComputers() {
    show('Kết nối email', `<div class="stack">
      <p>Một chương trình trên máy tính của bạn đọc thư, lọc thông tin cá nhân rồi gửi phần văn bản còn lại đến lịch này.</p>
      <div class="actions">${btn('newCode', 'Tạo mã ghép nối', 'primary')}${btn('reloadAgents', 'Làm mới danh sách', 'box')}</div>
      <div id="pairStatus"></div>
      ${pairingSteps()}
      <h3>Máy tính đã kết nối</h3>
      <div id="agentList"></div><small id="agentRefresh" role="status"></small>
      <p class="alert" role="alert"></p></div>`);
    updateList(computers);
    on('newCode', () => newCode());
    on('reloadAgents', () => {
      let next;
      run(async () => { next = await request('agents'); }, () => updateList(next));
    });

    const list = el('#agentList');
    let reading = false, ticks = 0;
    timer = setInterval(async () => {
      if (!dialog.open || !list.isConnected) return clearInterval(timer);
      if (expires) countdown();
      if (++ticks % (expires ? 5 : 30) || reading || dialog.inert || document.hidden) return;
      const current = revision;
      const active = () => dialog.open && list.isConnected && !dialog.inert && revision === current;
      reading = true;
      try {
        const next = await request('agents', 'GET', undefined, AbortSignal.timeout(8000));
        if (!active()) return;
        el('#agentRefresh').textContent = '';
        if (JSON.stringify(next) !== JSON.stringify(computers)) updateList(next);
      } catch (error) {
        if (!active()) return;
        if (['login_required', 'session_required', 'workspace_required'].includes(error.code))
          run(() => { throw error; });
        else el('#agentRefresh').textContent = 'Chưa cập nhật được danh sách. Sẽ tự thử lại.';
      } finally {
        reading = false;
      }
    }, 1000);
  }

  showComputers();
}
