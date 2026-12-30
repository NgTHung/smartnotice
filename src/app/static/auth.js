import { campus, logo, profileFields } from './ui.js';

function render() {
  const register = location.hash === '#register';
  const action = register ? 'Đăng ký' : 'Đăng nhập';
  document.title = action + ' · SmartNotice';
  const root = document.querySelector('#auth');
  root.innerHTML = `<div class="authCard card">
      <div class="authScene">
        <div class="brand">${logo}SmartNotice</div>
        <div class="authIntro"><p>Lịch sinh viên</p>
          Theo dõi lịch học, hạn nộp và thông báo từ trường ở cùng một nơi.</div>
        ${campus}
      </div>
      <section class="authPanel">
        <div class="spread"><h1 tabindex="-1">${action}</h1><small class="previewNote">Bản xem trước</small></div>
        <p class="sub">${register ? 'Tất cả các trường đều bắt buộc.' : 'Nhập thông tin tài khoản sinh viên của bạn.'}</p>
        <form id="${register ? 'register' : 'login'}" class="stack" method="dialog">
          <div class="${register ? 'fields' : 'stack'}">
            <label class="field">Tên đăng nhập
              <input name="username" autocomplete="username" autocapitalize="none" spellcheck="false" required
                maxlength="32" pattern="[a-zA-Z0-9._\\-]{3,32}" title="3–32 ký tự gồm chữ cái không dấu, số, dấu chấm, gạch dưới hoặc gạch ngang">
              ${register ? '<small>3–32 ký tự gồm a–z, 0–9, dấu chấm, _ hoặc -</small>' : ''}
            </label>
            <div class="field"><label for="password">Mật khẩu</label>
              <span class="passwordField"><input id="password" name="password" type="password" required maxlength="128"
                autocomplete="${register ? 'new-password' : 'current-password'}"
                pattern=".*\\S.*" ${register ? 'minlength="12"' : ''}>
                <button type="button" class="link" aria-label="Hiện mật khẩu">Hiện</button></span>
              ${register ? '<small>Từ 12 đến 128 ký tự</small>' : ''}
            </div>
          </div>
          ${register ? `<h2>Hồ sơ sinh viên</h2>
            <div class="fields">
              <label class="field">Họ và tên<input name="full_name" autocomplete="name" maxlength="60" required pattern=".*\\S.*"></label>
              ${profileFields()}
            </div>` : ''}
          <p role="status" class="authStatus"></p>
          <button class="primary">${action}</button>
        </form>
        <div class="authSwitch">${register
          ? 'Đã có tài khoản? <a href="#login">Đăng nhập</a>'
          : 'Chưa có tài khoản? <a href="#register">Đăng ký</a>'}</div>
      </section>
    </div>`;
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
    password.value = '';
    if (password.type === 'text') toggle.click();
    status.textContent = register
      ? 'Thông tin hợp lệ. Bản xem trước chưa tạo tài khoản.'
      : 'Đã kiểm tra định dạng. Bản xem trước chưa xác thực tài khoản.';
  };
  window.scrollTo(0, 0);
}

window.addEventListener('hashchange', render);
render();
