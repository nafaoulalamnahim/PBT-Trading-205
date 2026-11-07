// auth.js - login and register page
// show/hide password, password strength bar and quick checks before sending
// (the server checks everything again anyway)

(function () {
    const script = document.currentScript;
    const MIN = Number(script && script.dataset.min) || 8;
    const NAME_RE = /^[A-Za-z0-9_-]{1,32}$/;
    const $ = (id) => document.getElementById(id);
    const form = $("authForm");
    if (!form) return;
    const register = Boolean($("confirm"));

    // the browser keeps "#/chat" etc. through the redirect to this page, but never
    // sends it to the server - add it to "next" so we return to the same view
    const next = form.querySelector('input[name="next"]');
    if (next && location.hash && !next.value.includes("#")) next.value += location.hash;

    document.querySelectorAll(".pw-toggle").forEach((btn) => {
        btn.addEventListener("click", () => {
            const input = $(btn.dataset.for);
            const show = input.type === "password";
            input.type = show ? "text" : "password";
            btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
            btn.querySelector("use").setAttribute("href", show ? "#i-eye-off" : "#i-eye");
        });
    });

    // password strength from 0 to 4
    function strength(pw) {
        if (!pw) return 0;
        let score = 0;
        if (pw.length >= MIN) score++;
        if (pw.length >= 12) score++;
        if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
        if (/\d/.test(pw)) score++;
        if (/[^A-Za-z0-9]/.test(pw)) score++;
        return pw.length < MIN ? Math.min(score, 1) : Math.min(score, 4);
    }
    const LABELS = ["", "Too weak", "Fair", "Good", "Strong"];

    if (register) {
        $("password").addEventListener("input", () => {
            const pw = $("password").value;
            const s = strength(pw);
            $("meterBar").style.width = `${s * 25}%`;
            $("meterBar").dataset.level = String(s);
            // message under the strength bar
            let text = LABELS[s];
            const missing = MIN - pw.length;
            if (!pw) text = `At least ${MIN} characters`;
            else if (missing === 1) text = "1 more character needed";
            else if (missing > 1) text = `${missing} more characters needed`;
            $("meterText").textContent = text;
        });
    }

    form.addEventListener("submit", (e) => {
        const name = $("username").value.trim();
        const pw = $("password").value;
        let msg = "";
        if (!NAME_RE.test(name)) msg = "Usernames use 1–32 letters, digits, _ or -";
        else if (!pw) msg = "Enter your password";
        else if (register && pw.length < MIN) msg = `Passwords need at least ${MIN} characters`;
        else if (register && pw !== $("confirm").value) msg = "The two passwords do not match";
        else if (register && $("invite") && !$("invite").value.trim()) msg = "Enter the invite code from your group";
        if (msg) {
            e.preventDefault();
            $("clientError").textContent = msg;
            return;
        }
        $("authSubmit").disabled = true;
        $("authSubmit").textContent = register ? "Creating account…" : "Signing in…";
    });
})();
