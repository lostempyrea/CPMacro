using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Windows.Forms;

namespace CpMacroChildSessionHost
{
    [ComImport]
    [Guid("302D8188-0052-4807-806A-362B628F9AC5")]
    [InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMsRdpExtendedSettings
    {
        void put_Property(
            [MarshalAs(UnmanagedType.BStr)] string bstrPropertyName,
            [In] ref object pValue);

        void get_Property(
            [MarshalAs(UnmanagedType.BStr)] string bstrPropertyName,
            [Out] out object pValue);
    }

    internal sealed class RdpAxHost : AxHost
    {
        public RdpAxHost(string clsid) : base(clsid)
        {
        }
    }

    public sealed class ChildSessionForm : Form
    {
        private const int WM_SIZING = 0x0214;
        private const int WMSZ_LEFT = 1;
        private const int WMSZ_RIGHT = 2;
        private const int WMSZ_TOP = 3;
        private const int WMSZ_TOPLEFT = 4;
        private const int WMSZ_TOPRIGHT = 5;
        private const int WMSZ_BOTTOM = 6;
        private const int WMSZ_BOTTOMLEFT = 7;
        private const int WMSZ_BOTTOMRIGHT = 8;

        [StructLayout(LayoutKind.Sequential)]
        private struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        private static readonly string[] RdpClsids = new[]
        {
            "3F859AA3-C2D4-4FAA-B0E4-FD0C9C4E5E3A", // MsRdpClient12NotSafeForScripting
            "A0C63C30-F08D-4AB4-907C-34905D770C7D", // MsRdpClient11NotSafeForScripting
            "8B918B82-7985-4C24-89DF-C33AD2BBFBCD", // MsRdpClient10NotSafeForScripting
            "A3BC03A0-041D-42E3-AD22-882B7865C9C5"  // MsRdpClient9NotSafeForScripting
        };

        private static readonly Regex RobloxReadyRegex = new Regex(
            "\"roblox_ready\"\\s*:\\s*true",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private static readonly Regex StateRegex = new Regex(
            "\"state\"\\s*:\\s*\"([^\"]*)\"",
            RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private readonly int _desktopWidth;
        private readonly int _desktopHeight;
        private readonly bool _selfTest;
        private readonly string _user;
        private readonly string _domain;
        private readonly string _password;
        private readonly string _statusFile;
        private readonly int _hostPid;
        private readonly string _leaseFile;

        private RdpAxHost _axHost;
        private object _ocx;
        private string _activeClsid;
        private Timer _selfTestTimer;
        private Timer _statusPollTimer;
        private Timer _hostWatchTimer;
        private Stopwatch _splashWatch;

        private Panel _splashPanel;
        private Label _titleLabel;
        private Label _statusLabel;
        private Button _revealButton;
        private bool _revealed;

        public ChildSessionForm(
            int desktopWidth,
            int desktopHeight,
            bool selfTest,
            string user,
            string domain,
            string password,
            string statusFile,
            int hostPid,
            string leaseFile)
        {
            _desktopWidth = desktopWidth;
            _desktopHeight = desktopHeight;
            _selfTest = selfTest;
            _user = user ?? string.Empty;
            _domain = domain ?? string.Empty;
            _password = password ?? string.Empty;
            _statusFile = statusFile ?? string.Empty;
            _hostPid = hostPid;
            _leaseFile = leaseFile ?? string.Empty;

            Text = "CPMacro \u2014 Background Child Session (Sol's RNG)";
            ClientSize = new Size(1280, 720);
            MinimumSize = new Size(640, 390);
            BackColor = Color.FromArgb(11, 15, 23);

            if (_selfTest)
            {
                StartPosition = FormStartPosition.Manual;
                Location = new Point(-32000, -32000);
                ShowInTaskbar = false;
                Opacity = 0.01;
            }
            else
            {
                StartPosition = FormStartPosition.CenterScreen;
                BuildSplashOverlay();
            }
        }

        private void BuildSplashOverlay()
        {
            _splashPanel = new Panel
            {
                Dock = DockStyle.Fill,
                BackColor = Color.FromArgb(11, 15, 23),
            };

            var container = new TableLayoutPanel
            {
                Dock = DockStyle.Fill,
                ColumnCount = 1,
                RowCount = 5,
                BackColor = Color.FromArgb(11, 15, 23),
            };
            container.RowStyles.Add(new RowStyle(SizeType.Percent, 38f));
            container.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            container.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            container.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            container.RowStyles.Add(new RowStyle(SizeType.Percent, 42f));

            _titleLabel = new Label
            {
                Text = "\ud83d\udd25 CPMacro \u2014 \u0110ang m\u1edf th\u1eb3ng Roblox ch\u1ea1y ng\u1ea7m (Sol's RNG)...",
                ForeColor = Color.FromArgb(248, 250, 252),
                Font = new Font("Segoe UI", 16f, FontStyle.Bold),
                AutoSize = true,
                Anchor = AnchorStyles.None,
                TextAlign = ContentAlignment.MiddleCenter,
                Padding = new Padding(16, 8, 16, 8),
            };

            _statusLabel = new Label
            {
                Text = "\u0110ang kh\u1edfi t\u1ea1o phi\u00ean Child Session & t\u1ef1 \u0111\u1ed9ng \u0111\u0103ng nh\u1eadp...",
                ForeColor = Color.FromArgb(148, 163, 184),
                Font = new Font("Segoe UI", 10.5f, FontStyle.Regular),
                AutoSize = true,
                Anchor = AnchorStyles.None,
                TextAlign = ContentAlignment.MiddleCenter,
                Padding = new Padding(16, 4, 16, 16),
            };

            _revealButton = new Button
            {
                Text = "Hi\u1ec7n m\u00e0n h\u00ecnh Roblox",
                AutoSize = true,
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(30, 41, 59),
                ForeColor = Color.FromArgb(226, 232, 240),
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold),
                Padding = new Padding(14, 7, 14, 7),
                Anchor = AnchorStyles.None,
                Visible = false,
                Cursor = Cursors.Hand,
            };
            _revealButton.FlatAppearance.BorderColor = Color.FromArgb(71, 85, 105);
            _revealButton.Click += (s, ev) => RevealRdpHost();

            container.Controls.Add(new Panel { Height = 1 }, 0, 0);
            container.Controls.Add(_titleLabel, 0, 1);
            container.Controls.Add(_statusLabel, 0, 2);
            container.Controls.Add(_revealButton, 0, 3);
            container.Controls.Add(new Panel { Height = 1 }, 0, 4);

            _splashPanel.Controls.Add(container);
            Controls.Add(_splashPanel);
            _splashPanel.BringToFront();
        }

        private void RevealRdpHost()
        {
            if (_revealed) return;
            _revealed = true;
            if (_statusPollTimer != null)
            {
                _statusPollTimer.Stop();
                _statusPollTimer.Dispose();
                _statusPollTimer = null;
            }
            if (_splashPanel != null)
            {
                _splashPanel.Visible = false;
            }
            if (_axHost != null)
            {
                _axHost.Visible = true;
                _axHost.BringToFront();
            }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_SIZING && _desktopWidth > 0 && _desktopHeight > 0)
            {
                try
                {
                    RECT rc = (RECT)Marshal.PtrToStructure(m.LParam, typeof(RECT));
                    int chromeW = Math.Max(0, Width - ClientSize.Width);
                    int chromeH = Math.Max(0, Height - ClientSize.Height);
                    double ratio = (double)_desktopWidth / _desktopHeight;

                    int clientW = Math.Max(320, (rc.Right - rc.Left) - chromeW);
                    int clientH = Math.Max(180, (rc.Bottom - rc.Top) - chromeH);

                    int edge = m.WParam.ToInt32();
                    if (edge == WMSZ_TOP || edge == WMSZ_BOTTOM)
                    {
                        int newClientW = (int)Math.Round(clientH * ratio);
                        rc.Right = rc.Left + newClientW + chromeW;
                    }
                    else
                    {
                        int newClientH = (int)Math.Round(clientW / ratio);
                        if (edge == WMSZ_TOPLEFT || edge == WMSZ_TOPRIGHT)
                        {
                            rc.Top = rc.Bottom - (newClientH + chromeH);
                        }
                        else
                        {
                            rc.Bottom = rc.Top + newClientH + chromeH;
                        }
                    }

                    Marshal.StructureToPtr(rc, m.LParam, false);
                    m.Result = (IntPtr)1;
                }
                catch
                {
                }
            }
            base.WndProc(ref m);
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            if (!_selfTest && (_hostPid > 0 || !string.IsNullOrEmpty(_leaseFile)))
            {
                _hostWatchTimer = new Timer();
                _hostWatchTimer.Interval = 1500;
                _hostWatchTimer.Tick += OnHostWatchTick;
                _hostWatchTimer.Start();
            }
            BeginInvoke((MethodInvoker)ConnectChildSession);
        }

        private void OnHostWatchTick(object sender, EventArgs e)
        {
            bool shouldExit = false;
            if (_hostPid > 0)
            {
                try
                {
                    using (var proc = Process.GetProcessById(_hostPid))
                    {
                        if (proc.HasExited)
                        {
                            shouldExit = true;
                        }
                    }
                }
                catch (ArgumentException)
                {
                    shouldExit = true;
                }
                catch
                {
                }
            }

            if (!shouldExit && !string.IsNullOrEmpty(_leaseFile))
            {
                if (!File.Exists(_leaseFile))
                {
                    shouldExit = true;
                }
            }

            if (shouldExit)
            {
                if (_hostWatchTimer != null)
                {
                    _hostWatchTimer.Stop();
                    _hostWatchTimer.Dispose();
                    _hostWatchTimer = null;
                }
                DisconnectSafely();
                Close();
            }
        }

        private static Exception GetInnermostException(Exception ex)
        {
            Exception current = ex;
            while (current is TargetInvocationException && current.InnerException != null)
            {
                current = current.InnerException;
            }
            return current;
        }

        private static string UnwrapException(Exception ex, string step)
        {
            Exception root = GetInnermostException(ex);
            if (root == null)
            {
                return string.IsNullOrEmpty(step) ? "Unknown error" : (step + ": Unknown error");
            }
            int hr = Marshal.GetHRForException(root);
            string formatted = string.Format(
                "{0} (0x{1:X8}): {2}",
                root.GetType().Name,
                unchecked((uint)hr),
                root.Message ?? string.Empty);
            return string.IsNullOrEmpty(step) ? formatted : (step + " -> " + formatted);
        }

        private static object TryGetProperty(object target, string propName)
        {
            if (target == null) return null;
            try
            {
                return target.GetType().InvokeMember(
                    propName,
                    BindingFlags.GetProperty,
                    null,
                    target,
                    null);
            }
            catch
            {
                return null;
            }
        }

        private static bool TrySetProperty(object target, string propName, object value)
        {
            if (target == null) return false;
            try
            {
                target.GetType().InvokeMember(
                    propName,
                    BindingFlags.SetProperty,
                    null,
                    target,
                    new object[] { value });
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static object GetAdvancedSettings(object ocx)
        {
            string[] names = new[]
            {
                "AdvancedSettings9",
                "AdvancedSettings8",
                "AdvancedSettings7",
                "AdvancedSettings2"
            };
            foreach (string name in names)
            {
                object adv = TryGetProperty(ocx, name);
                if (adv != null)
                {
                    return adv;
                }
            }
            return null;
        }

        private void ReportSelfTestError(string step, Exception ex)
        {
            Exception root = GetInnermostException(ex);
            int hr = root != null ? Marshal.GetHRForException(root) : 0;
            string msg = root != null
                ? (root.GetType().Name + ": " + (root.Message ?? string.Empty)).Replace("\r", " ").Replace("\n", " ")
                : "Unknown error";
            Console.Out.WriteLine(string.Format(
                "SELF_TEST_ERROR step={0} hresult=0x{1:X8} msg={2}",
                step,
                unchecked((uint)hr),
                msg));
            Console.Out.Flush();
            DisconnectSafely();
            Environment.Exit(1);
        }

        private void ConnectChildSession()
        {
            Exception lastError = null;
            foreach (string clsid in RdpClsids)
            {
                RdpAxHost candidate = null;
                try
                {
                    candidate = new RdpAxHost(clsid);
                    candidate.Dock = DockStyle.Fill;
                    Controls.Add(candidate);
                    if (_splashPanel != null)
                    {
                        _splashPanel.BringToFront();
                    }
                    candidate.CreateControl();

                    object ocx = candidate.GetOcx();
                    if (ocx == null)
                    {
                        throw new InvalidOperationException("RDP ActiveX GetOcx() returned null.");
                    }

                    _axHost = candidate;
                    _ocx = ocx;
                    _activeClsid = clsid;
                    break;
                }
                catch (Exception ex)
                {
                    lastError = ex;
                    if (candidate != null)
                    {
                        Controls.Remove(candidate);
                        candidate.Dispose();
                    }
                }
            }

            if (_ocx == null)
            {
                if (_selfTest)
                {
                    ReportSelfTestError(
                        "create_control",
                        lastError ?? new InvalidOperationException("Failed to create any RDP ActiveX control."));
                    return;
                }

                MessageBox.Show(
                    "Kh\u00f4ng th\u1ec3 kh\u1edfi t\u1ea1o RDP ActiveX Control (NotSafeForScripting).\n\nChi ti\u1ebft: " +
                    UnwrapException(lastError, "create_control"),
                    "CPMacro Child Session Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                Close();
                return;
            }

            string step = "init";
            try
            {
                Type ocxType = _ocx.GetType();

                step = "set_server";
                ocxType.InvokeMember("Server", BindingFlags.SetProperty, null, _ocx, new object[] { "localhost" });

                step = "set_credentials";
                if (!string.IsNullOrEmpty(_user))
                {
                    TrySetProperty(_ocx, "UserName", _user);
                }
                if (!string.IsNullOrEmpty(_domain))
                {
                    TrySetProperty(_ocx, "Domain", _domain);
                }

                step = "set_desktop_size";
                ocxType.InvokeMember("DesktopWidth", BindingFlags.SetProperty, null, _ocx, new object[] { _desktopWidth });
                ocxType.InvokeMember("DesktopHeight", BindingFlags.SetProperty, null, _ocx, new object[] { _desktopHeight });

                step = "get_advanced_settings";
                object adv = GetAdvancedSettings(_ocx);
                if (adv == null)
                {
                    throw new InvalidOperationException("No AdvancedSettings (9/8/7/2) interface available.");
                }

                step = "set_enable_credssp";
                bool credSspSet = false;
                string[] credAdvProps = new[] { "AdvancedSettings9", "AdvancedSettings8", "AdvancedSettings7" };
                foreach (string propName in credAdvProps)
                {
                    object credAdv = TryGetProperty(_ocx, propName);
                    if (credAdv != null && TrySetProperty(credAdv, "EnableCredSspSupport", true))
                    {
                        credSspSet = true;
                        break;
                    }
                }
                if (!credSspSet)
                {
                    throw new InvalidOperationException(
                        "Failed to set EnableCredSspSupport = true on AdvancedSettings9, AdvancedSettings8, or AdvancedSettings7.");
                }

                step = "set_advanced_options";
                TrySetProperty(adv, "SmartSizing", true);
                TrySetProperty(adv, "AuthenticationLevel", 0);
                TrySetProperty(adv, "RedirectClipboard", false);
                TrySetProperty(adv, "RedirectPrinters", false);
                TrySetProperty(adv, "RedirectDrives", false);
                TrySetProperty(adv, "RedirectSmartCards", false);
                if (!string.IsNullOrEmpty(_password))
                {
                    TrySetProperty(adv, "ClearTextPassword", _password);
                }

                step = "set_connect_to_child_session";
                IMsRdpExtendedSettings ext = _ocx as IMsRdpExtendedSettings;
                if (ext == null)
                {
                    throw new InvalidOperationException("IMsRdpExtendedSettings interface is not available.");
                }
                object connectToChild = true;
                ext.put_Property("ConnectToChildSession", ref connectToChild);

                step = "connect";
                ocxType.InvokeMember("Connect", BindingFlags.InvokeMethod, null, _ocx, null);

                if (_selfTest)
                {
                    _selfTestTimer = new Timer();
                    _selfTestTimer.Interval = 1500;
                    _selfTestTimer.Tick += OnSelfTestTimerTick;
                    _selfTestTimer.Start();
                }
                else
                {
                    _axHost.Visible = false;
                    if (_splashPanel != null)
                    {
                        _splashPanel.Visible = true;
                        _splashPanel.BringToFront();
                    }
                    _splashWatch = Stopwatch.StartNew();
                    _statusPollTimer = new Timer();
                    _statusPollTimer.Interval = 350;
                    _statusPollTimer.Tick += OnStatusPollTick;
                    _statusPollTimer.Start();
                }
            }
            catch (Exception ex)
            {
                if (_selfTest)
                {
                    ReportSelfTestError(step, ex);
                    return;
                }

                MessageBox.Show(
                    "Kh\u00f4ng th\u1ec3 k\u1ebft n\u1ed1i Windows Child Session.\nH\u00e3y \u0111\u1ea3m b\u1ea3o \u0111ang ch\u1ea1y Windows 10/11 Pro v\u00e0 \u0111\u00e3 b\u1eadt Child Sessions.\n\nChi ti\u1ebft: " +
                    UnwrapException(ex, step),
                    "CPMacro Child Session Connect Error",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
            }
        }

        private void OnStatusPollTick(object sender, EventArgs e)
        {
            if (_revealed) return;

            int elapsedSec = _splashWatch != null ? (int)_splashWatch.Elapsed.TotalSeconds : 0;
            if (elapsedSec >= 30 && _revealButton != null && !_revealButton.Visible)
            {
                _revealButton.Visible = true;
            }

            if (string.IsNullOrEmpty(_statusFile) || !File.Exists(_statusFile))
            {
                if (_statusLabel != null)
                {
                    _statusLabel.Text = string.Format(
                        "\u0110ang ch\u1edd phi\u00ean Child Session & Worker kh\u1edfi \u0111\u1ed9ng... ({0}s)",
                        elapsedSec);
                }
                return;
            }

            try
            {
                string json;
                using (var fs = new FileStream(_statusFile, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                using (var sr = new StreamReader(fs, Encoding.UTF8))
                {
                    json = sr.ReadToEnd();
                }

                if (RobloxReadyRegex.IsMatch(json))
                {
                    RevealRdpHost();
                    return;
                }

                if (_statusLabel != null)
                {
                    Match m = StateRegex.Match(json);
                    string state = m.Success ? m.Groups[1].Value : "INIT";
                    _statusLabel.Text = string.Format(
                        "Worker \u0111ang m\u1edf Roblox Sol's RNG ({0})... ({1}s)",
                        state,
                        elapsedSec);
                }
            }
            catch
            {
            }
        }

        private void OnSelfTestTimerTick(object sender, EventArgs e)
        {
            if (_selfTestTimer != null)
            {
                _selfTestTimer.Stop();
                _selfTestTimer.Dispose();
                _selfTestTimer = null;
            }

            try
            {
                object connectedObj = _ocx.GetType().InvokeMember(
                    "Connected",
                    BindingFlags.GetProperty,
                    null,
                    _ocx,
                    null);
                int connected = Convert.ToInt32(connectedObj);

                if (connected == 1 || connected == 2)
                {
                    Console.Out.WriteLine(string.Format(
                        "SELF_TEST_OK clsid={0} connected={1}",
                        _activeClsid,
                        connected));
                    Console.Out.Flush();
                    DisconnectSafely();
                    Environment.Exit(0);
                    return;
                }

                object extReasonObj = TryGetProperty(_ocx, "ExtendedDisconnectReason");
                string extReason = extReasonObj != null ? extReasonObj.ToString() : "unknown";
                ReportSelfTestError(
                    "post_connect",
                    new InvalidOperationException(
                        string.Format("Connected={0} (ExtendedDisconnectReason={1})", connected, extReason)));
            }
            catch (Exception ex)
            {
                ReportSelfTestError("read_connected", ex);
            }
        }

        private void DisconnectSafely()
        {
            if (_ocx != null)
            {
                try
                {
                    _ocx.GetType().InvokeMember("Disconnect", BindingFlags.InvokeMethod, null, _ocx, null);
                }
                catch
                {
                }
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (_selfTestTimer != null)
            {
                _selfTestTimer.Stop();
                _selfTestTimer.Dispose();
                _selfTestTimer = null;
            }
            if (_statusPollTimer != null)
            {
                _statusPollTimer.Stop();
                _statusPollTimer.Dispose();
                _statusPollTimer = null;
            }
            if (_hostWatchTimer != null)
            {
                _hostWatchTimer.Stop();
                _hostWatchTimer.Dispose();
                _hostWatchTimer = null;
            }
            DisconnectSafely();
            base.OnFormClosing(e);
        }

        [STAThread]
        public static void Main(string[] args)
        {
            int width = 1920;
            int height = 1080;
            bool selfTest = false;
            bool stdinCreds = false;
            string statusFile = string.Empty;
            int hostPid = 0;
            string leaseFile = string.Empty;
            int dimIndex = 0;

            for (int i = 0; i < args.Length; i++)
            {
                string arg = args[i];
                if (string.Equals(arg, "--self-test", StringComparison.OrdinalIgnoreCase))
                {
                    selfTest = true;
                    continue;
                }
                if (string.Equals(arg, "--stdin-creds", StringComparison.OrdinalIgnoreCase))
                {
                    stdinCreds = true;
                    continue;
                }
                if (string.Equals(arg, "--status-file", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    statusFile = args[++i];
                    continue;
                }
                if (string.Equals(arg, "--host-pid", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    int parsedPid;
                    if (int.TryParse(args[++i], out parsedPid) && parsedPid > 0)
                    {
                        hostPid = parsedPid;
                    }
                    continue;
                }
                if (string.Equals(arg, "--lease-file", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                {
                    leaseFile = args[++i];
                    continue;
                }
                int val;
                if (int.TryParse(arg, out val))
                {
                    if (dimIndex == 0 && val >= 800) width = val;
                    else if (dimIndex == 1 && val >= 600) height = val;
                    dimIndex++;
                }
            }

            string user = string.Empty;
            string domain = string.Empty;
            string password = string.Empty;
            if (stdinCreds)
            {
                try
                {
                    using (var sr = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false)))
                    {
                        user = sr.ReadLine() ?? string.Empty;
                        domain = sr.ReadLine() ?? string.Empty;
                        password = sr.ReadLine() ?? string.Empty;
                    }
                }
                catch
                {
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new ChildSessionForm(width, height, selfTest, user, domain, password, statusFile, hostPid, leaseFile));
        }
    }
}
