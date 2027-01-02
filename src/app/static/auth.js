import { btn, campus, el, logo, profileFields } from './ui.js';
import { esc } from './model.js';

export function signIn(service, register, submit, message = '') {
  const action = register ? 'Đăng ký' : 'Đăng nhập';
  document.title = action + ' · SmartNotice';
  const root = el('#app');
  root.innerHTML = `<main class="auth"><div class="authCard card">
      <div class="authScene">
        <div class="brand">${logo}SmartNotice</div>
        <div class="authIntro"><p>Lịch sinh viên</p>
          Theo dõi lịch học, hạn nộp và thông báo từ trường ở cùng một nơi.</div>
        ${campus}
      </div>
      <section class="authPanel">
        <div class="spread"><h1 tabindex="-1">${action}</h1></div>
        <p class="sub">${register ? 'Chọn tên không tiết lộ danh tính. Tài khoản mới sẽ bị xóa khi phiên đăng nhập đầu tiên kết thúc nếu bạn chưa đồng ý lưu dữ liệu.' : 'Nhập thông tin tài khoản sinh viên của bạn.'}</p>
        <form id="${register ? 'register' : 'login'}" class="stack" method="dialog">
          <div class="${register ? 'fields' : 'stack'}">
            <label class="field">Tên đăng nhập
              <input name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required
                maxlength="${register ? 32 : 64}" ${register ? `pattern="[a-zA-Z0-9._\\-]{3,32}" title="3–32 ký tự gồm chữ cái không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang"` : ''}>
              ${register ? '<small>3–32 ký tự gồm a–z, 0–9, dấu chấm, _ hoặc -</small>' : ''}
            </label>
            <div class="field"><label for="password">Mật khẩu</label>
              <span class="passwordField"><input id="password" name="password" type="password" required maxlength="128"
                autocomplete="${register ? 'new-password' : 'current-password'}"
                ${register ? 'minlength="12"' : ''}>
                <button type="button" class="link" aria-label="Hiện mật khẩu">Hiện</button></span>
              ${register ? '<small>Từ 12 đến 128 ký tự</small>' : ''}
            </div>
          </div>
          ${register ? `<h2>Hồ sơ sinh viên</h2>
            <div class="fields">
              ${profileFields(service.options)}
            </div>` : ''}
          <p role="status" class="authStatus">${esc(message)}</p>
          <button class="primary">${action}</button>
        </form>
        <div class="authSwitch">
          ${service.registration ? (register
            ? 'Đã có tài khoản? ' + btn('login', 'Đăng nhập', 'link')
            : 'Chưa có tài khoản? ' + btn('register', 'Đăng ký', 'link')) : 'Máy chủ đã đóng đăng ký.'}
          <br>${btn('restart', 'Dùng thử với dữ liệu mẫu', 'link')}
        </div>
      </section>
    </div></main>`;
  const form = root.querySelector('form');
  const password = form.elements.password;
  const toggle = form.querySelector('.passwordField button');
  const status = form.querySelector('[role=status]');
  toggle.onclick = () => {
    const reveal = password.type === 'password';
    password.type = reveal ? 'text' : 'password';
    toggle.textContent = reveal ? 'Ẩn' : 'Hiện';
    toggle.setAttribute('aria-label', toggle.textContent + ' mật khẩu');
  };
  form.oninput = () => { status.textContent = ''; };
  form.onsubmit = (event) => {
    event.preventDefault();
    const { username, password: secret, ...profile } = Object.fromEntries(new FormData(form));
    password.value = '';
    if (password.type === 'text') toggle.click();
    if (register) profile.cohort = Number(profile.cohort);
    submit(form.id, username, secret, register ? profile : null);
  };
  window.scrollTo(0, 0);
}

// Raise TERMS_VERSION in workspaces.py when this text changes its meaning.
export const storageTerms = `<p>SmartNotice lưu lịch trên máy chủ để bạn mở lại từ các thiết bị khác. Dữ liệu gồm nội dung thông báo đã tự động lọc thông tin cá nhân, công việc, lịch sử, câu trả lời, hồ sơ sinh viên, liên kết lịch, tên các máy tính đã kết nối và thời điểm gửi thư gần nhất của chúng.</p>
    <p>Dữ liệu trên đĩa được mã hóa, trừ tên máy tính đã kết nối và thời điểm gửi thư. Người vận hành có thể đọc được tất cả. Bộ lọc có thể bỏ sót thông tin cá nhân. Hãy kiểm tra thông báo trước khi thêm.</p>
    <p>Nếu bạn kết nối email, chương trình trên máy tính của bạn lọc thông tin cá nhân rồi gửi phần văn bản còn lại và ngày gửi thư đến đây. Một máy tính của nhóm SmartNotice đọc văn bản để tìm công việc. Nếu máy đó không trả lời được, Hugging Face sẽ đọc. Thư không được dùng để nghiên cứu hoặc huấn luyện.</p>
    <p>Mỗi việc cùng lịch sử được xóa sau 90 ngày kể từ mốc ngày hoặc thay đổi cuối cùng. Dữ liệu lịch được xóa sau 180 ngày kể từ lần đăng nhập cuối hoặc lần đồng ý điều khoản này, tùy mốc nào muộn hơn, hoặc khi bạn yêu cầu xóa. Bản sao lưu có thể tồn tại lâu hơn. Tên đăng nhập và thời điểm đăng nhập được giữ đến khi xóa tài khoản.</p>`;

export function storageNotice(username) {
  el('#app').innerHTML = `<main class="wide"><section class="card panelBox stack">
    <h1>Lưu lịch của ${esc(username)}</h1>
    ${storageTerms}
    <p class="authStatus" role="status"></p>
    <div class="actions">${btn('accept', 'Đồng ý và tiếp tục', 'primary')}${btn('signOut', 'Đăng xuất', 'box')}${btn('deleteAccount', 'Xóa tài khoản', 'trash')}</div>
  </section></main>`;
}
