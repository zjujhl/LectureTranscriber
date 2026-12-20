// Setup window: checks the computer, unpacks the program, then lets setup\install.py do the downloads.
// Built by build.ps1 with the C# compiler that comes with Windows (C# 5), so there is nothing to install for building.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("课堂视频转文字 安装程序")]
[assembly: AssemblyProduct("课堂视频转文字")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace LectureTranscriberSetup
{
    public enum Level { Good, Warn, Bad }

    public class Finding
    {
        public Level Level;
        public string Text;
        public Finding(Level level, string text) { Level = level; Text = text; }
    }

    public static class Checks
    {
        public const double NeedGB = 16;
        public const string Marker = @"setup\installer-marker.txt";

        /// <summary>Windows and the graphics card. Takes a second or two.</summary>
        public static List<Finding> Computer()
        {
            var res = new List<Finding>();
            if (!Environment.Is64BitOperatingSystem || Environment.OSVersion.Version.Build < 17763)
                res.Add(new Finding(Level.Bad, "需要 64 位的 Windows 10（1809 以上）或 Windows 11"));
            else
                res.Add(new Finding(Level.Good, Environment.OSVersion.Version.Build >= 22000 ? "Windows 11" : "Windows 10"));
            res.Add(Card(Smi("name,driver_version,memory.total"), Smi("compute_cap")));
            return res;
        }

        static string Smi(string what)
        {
            foreach (var dir in new[] { Environment.SystemDirectory,
                Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"NVIDIA Corporation\NVSMI") })
            {
                var exe = Path.Combine(dir, "nvidia-smi.exe");
                if (!File.Exists(exe)) continue;
                try
                {
                    var info = new ProcessStartInfo(exe, "--query-gpu=" + what + " --format=csv,noheader,nounits")
                    { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true };
                    using (var p = Process.Start(info))
                    {
                        var text = p.StandardOutput.ReadToEndAsync();
                        if (!p.WaitForExit(20000)) { p.Kill(); return ""; }
                        return p.ExitCode == 0 ? text.Result.Trim() : "";
                    }
                }
                catch (Win32Exception) { }
            }
            return "";
        }

        static double Number(string s)
        {
            double v;
            return double.TryParse(s.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out v) ? v : 0;
        }

        /// <summary>Judges the output of nvidia-smi; with several cards the one with the most memory counts.</summary>
        public static Finding Card(string cards, string caps)
        {
            var rows = cards.Split('\n').Select(x => x.Split(',')).Where(x => x.Length == 3).ToList();
            if (rows.Count == 0)
                return new Finding(Level.Bad, "没有找到 NVIDIA 显卡，或者没装显卡驱动。这个程序必须有 NVIDIA 显卡才能用");
            int best = 0;
            for (int i = 1; i < rows.Count; i++) if (Number(rows[i][2]) > Number(rows[best][2])) best = i;
            string name = rows[best][0].Trim().Replace("NVIDIA ", "");
            double driver = Number(rows[best][1].Trim().Split('.')[0]), mb = Number(rows[best][2]);
            var capRows = caps.Split('\n');
            double cap = best < capRows.Length ? Number(capRows[best]) : 0;
            string gb = Math.Round(mb / 1024).ToString("0") + " GB";
            if (cap > 0 && cap < 7)
                return new Finding(Level.Bad, name + " 太旧了，需要 GTX 16 系列或 RTX 系列");
            if (mb < 5500)
                return new Finding(Level.Bad, name + " 的显存只有 " + gb + "，至少要 6 GB");
            if (driver < 528)
                return new Finding(Level.Bad, name + " 的驱动太旧（" + rows[best][1].Trim() + "），请先到 NVIDIA 官网更新驱动");
            if (mb < 7500)
                return new Finding(Level.Warn, name + "，显存 " + gb + "，可以用但比较紧，转写时请关掉游戏等软件");
            if (driver < 570)
                return new Finding(Level.Warn, name + "，显存 " + gb + "，驱动较旧，建议先更新");
            return new Finding(Level.Good, name + "，显存 " + gb);
        }

        public static bool Started(string folder)
        {
            return File.Exists(Path.Combine(folder, Marker));
        }

        public static Finding Folder(string folder)
        {
            try
            {
                if (folder.Length < 4 || folder[1] != ':' || folder[2] != '\\' || folder != Path.GetFullPath(folder).TrimEnd('\\'))
                    return new Finding(Level.Bad, "请选一个文件夹，例如 D:\\LectureTranscriber");
                if (folder.Any(c => c < ' ' || c > '~') || folder.Any(c => "%'\"&^;!".IndexOf(c) >= 0))
                    return new Finding(Level.Bad, "文件夹路径只能用英文字母、数字和空格，不能有中文");
                if (folder.Length > 60)
                    return new Finding(Level.Bad, "文件夹路径太长，请换一个短一点的");
                var drive = new DriveInfo(folder.Substring(0, 1));
                if (!drive.IsReady || drive.DriveType != DriveType.Fixed)
                    return new Finding(Level.Bad, "请装在电脑自己的硬盘上，不要用 U 盘或网络盘");
                if (File.Exists(folder))
                    return new Finding(Level.Bad, "这个名字已经被一个文件占用了，请换一个");
                bool started = Started(folder);
                if (!started && Directory.Exists(folder) && Directory.EnumerateFileSystemEntries(folder).Any())
                    return new Finding(Level.Bad, "这个文件夹里已经有别的东西，请换一个空的或新的文件夹");
                double free = drive.AvailableFreeSpace / 1073741824.0;
                if (started)
                    return new Finding(Level.Good, "上次装到一半或已经装过，会接着装，下载过的不用重新下载");
                if (free < NeedGB)
                    return new Finding(Level.Bad, string.Format("{0} 盘只剩 {1:0} GB，至少要 {2:0} GB", folder[0], Math.Floor(free), NeedGB));
                return new Finding(Level.Good, string.Format("{0} 盘剩余 {1:0} GB，装好后约占 11 GB", folder[0], Math.Floor(free)));
            }
            catch (Exception e)
            {
                if (e is ArgumentException || e is IOException || e is UnauthorizedAccessException || e is NotSupportedException)
                    return new Finding(Level.Bad, "这个文件夹不能用，请换一个");
                throw;
            }
        }

        /// <summary>An unfinished installation first, then the fixed drive with the most space.</summary>
        public static string Suggest()
        {
            var drives = DriveInfo.GetDrives().Where(d => d.DriveType == DriveType.Fixed && d.IsReady)
                .OrderByDescending(d => d.AvailableFreeSpace).Select(d => d.Name).ToList();
            foreach (var d in drives)
                for (int i = 1; i < 10; i++)
                    if (Started(Name(d, i))) return Name(d, i);
            foreach (var d in drives)
                for (int i = 1; i < 10; i++)
                    if (Folder(Name(d, i)).Level != Level.Bad) return Name(d, i);
            return Name(drives.Count > 0 ? drives[0] : "C:\\", 1);
        }

        static string Name(string drive, int i)
        {
            return drive + "LectureTranscriber" + (i == 1 ? "" : i.ToString());
        }
    }

    public static class Payload
    {
        public static void Extract(string root, Action<double> progress)
        {
            root = Path.GetFullPath(root);
            Directory.CreateDirectory(Path.Combine(root, "setup"));
            File.WriteAllText(Path.Combine(root, Checks.Marker), "Created by the installer. The uninstaller needs this file.\r\n");
            using (var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
            {
                int n = 0;
                foreach (var e in zip.Entries)
                {
                    var target = Path.GetFullPath(Path.Combine(root, e.FullName));
                    if (!target.StartsWith(root + "\\", StringComparison.OrdinalIgnoreCase)) throw new IOException("bad entry " + e.FullName);
                    if (e.FullName.EndsWith("/") || e.FullName.EndsWith("\\")) { Directory.CreateDirectory(target); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    e.ExtractToFile(target, true);
                    if (++n % 50 == 0) progress((double)n / zip.Entries.Count);
                }
            }
        }
    }

    /// <summary>Everything started in it ends with it, however the setup window ends.</summary>
    public class Job
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string name);
        [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int kind, IntPtr info, uint size);
        [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll")] static extern bool TerminateJobObject(IntPtr job, uint code);
        readonly IntPtr handle = CreateJobObject(IntPtr.Zero, null);

        public Job()
        {
            var info = Marshal.AllocHGlobal(144);  // JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            for (int i = 0; i < 144; i++) Marshal.WriteByte(info, i, 0);
            Marshal.WriteInt32(info, 16, 0x2000);  // KILL_ON_JOB_CLOSE
            SetInformationJobObject(handle, 9, info, 144);
            Marshal.FreeHGlobal(info);
        }

        public void Add(Process p) { AssignProcessToJobObject(handle, p.Handle); }
        public void Kill() { TerminateJobObject(handle, 1); }
    }

    public class SetupForm : Form
    {
        [DllImport("kernel32.dll")] static extern uint SetThreadExecutionState(uint flags);

        static readonly Color Ink = Color.FromArgb(0x1D, 0x24, 0x21), Soft = Color.FromArgb(0x5F, 0x6B, 0x65), Green = Color.FromArgb(0x1F, 0x5C, 0x4A),
            Amber = Color.FromArgb(0x8A, 0x5A, 0x00), Red = Color.FromArgb(0x9A, 0x33, 0x24), Paper = Color.FromArgb(0xF7, 0xF6, 0xF2);
        readonly Label head = new Label(), sub = new Label(), folderLabel = new Label(), findings = new Label(), folderFinding = new Label(), note = new Label(), detail = new Label();
        readonly TextBox folder = new TextBox();
        readonly Button browse = new Button(), main = new Button(), second = new Button();
        readonly ProgressBar bar = new ProgressBar();
        List<Finding> computer;
        Job job;
        string state = "start";  // start, work, failed, done
        bool cancelled;

        public SetupForm()
        {
            SuspendLayout();
            AutoScaleDimensions = new SizeF(96, 96);
            AutoScaleMode = AutoScaleMode.Dpi;
            Font = new Font("Microsoft YaHei UI", 9.5f);
            Text = "安装 课堂视频转文字";
            BackColor = Paper;
            ForeColor = Ink;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(600, 410);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }

            Put(head, 32, 26, 536, 40);
            head.Font = new Font("Microsoft YaHei UI", 17f, FontStyle.Bold);
            Put(sub, 34, 70, 532, 48);
            sub.ForeColor = Soft;
            Put(folderLabel, 34, 132, 300, 22);
            folderLabel.Text = "安装到";
            Put(folder, 36, 157, 430, 28);
            Put(browse, 476, 155, 90, 30);
            browse.Text = "更改…";
            Put(folderFinding, 34, 190, 532, 24);
            Put(findings, 34, 226, 532, 70);
            Put(bar, 36, 150, 530, 14);
            bar.Maximum = 10000;
            Put(detail, 34, 174, 532, 110);
            detail.ForeColor = Soft;
            Put(note, 34, 300, 532, 44);
            note.ForeColor = Soft;
            Put(second, 336, 356, 110, 36);
            Put(main, 456, 356, 110, 36);
            main.BackColor = Green;
            main.ForeColor = Color.White;
            main.FlatStyle = FlatStyle.Flat;
            main.FlatAppearance.BorderSize = 0;
            AcceptButton = main;
            ResumeLayout(false);

            folder.Text = Checks.Suggest();
            folder.TextChanged += delegate { Judge(); };
            browse.Click += delegate
            {
                using (var d = new FolderBrowserDialog { Description = "选择安装位置，会在里面新建 LectureTranscriber 文件夹" })
                    if (d.ShowDialog(this) == DialogResult.OK)
                        folder.Text = Checks.Started(d.SelectedPath) ? d.SelectedPath : Path.Combine(d.SelectedPath, "LectureTranscriber");
            };
            main.Click += delegate { MainClick(); };
            second.Click += delegate { SecondClick(); };
            FormClosing += delegate(object s, FormClosingEventArgs e) { if (state == "work" && e.CloseReason == CloseReason.UserClosing && !AskStop()) e.Cancel = true; };
            FormClosed += delegate { cancelled = true; if (job != null) job.Kill(); };
            Shown += delegate { ThreadPool.QueueUserWorkItem(delegate { var r = Checks.Computer(); Post(delegate { computer = r; Judge(); }); }); };
            ShowPage("start");
        }

        void Put(Control c, int x, int y, int w, int h)
        {
            c.SetBounds(x, y, w, h);
            Controls.Add(c);
        }

        void Post(Action a)
        {
            try { if (IsHandleCreated) BeginInvoke(a); } catch (InvalidOperationException) { }
        }

        public void ShowPage(string s)
        {
            state = s;
            bool start = s == "start";
            folderLabel.Visible = folder.Visible = browse.Visible = folderFinding.Visible = findings.Visible = start;
            bar.Visible = s == "work" || s == "failed";
            detail.Visible = !start;
            main.Visible = s != "work";
            main.Enabled = true;
            main.BackColor = Green;
            second.Visible = true;
            detail.ForeColor = s == "failed" ? Red : Soft;
            note.Text = "";
            if (start)
            {
                head.Text = "课堂视频转文字";
                sub.Text = "把课堂视频转成 Word 文字稿和字幕，全程在自己的电脑上完成，不上传视频。\r\n安装时要联网下载约 9.6 GB。";
                main.Text = "开始安装";
                second.Text = "退出";
                Judge();
            }
            else if (s == "work")
            {
                head.Text = "正在安装";
                sub.Text = "可以最小化去做别的事，电脑不会自动睡眠。";
                note.Text = "中途关掉也没关系，下次打开这个安装包会接着装。";
                second.Text = "停止";
            }
            else if (s == "failed")
            {
                head.Text = "还没有装好";
                sub.Text = "处理好下面的问题后点“重试”，已经完成的部分不会重来。";
                main.Text = "重试";
                second.Text = "查看日志";
            }
            else
            {
                head.Text = "装好了";
                sub.Text = "已经试转过一小段录音，可以正常使用。";
                detail.Text = "桌面上有“课堂视频转文字”的快捷方式，双击打开，把视频拖进去就行。\r\n\r\n不想用了，可以在 Windows 的“设置 → 应用”里卸载。";
                main.Text = "打开";
                second.Text = "完成";
            }
        }

        static string Line(Finding f)
        {
            return (f.Level == Level.Good ? "✓  " : f.Level == Level.Warn ? "！ " : "✕  ") + f.Text;
        }

        static Color Shade(Level l)
        {
            return l == Level.Good ? Green : l == Level.Warn ? Amber : Red;
        }

        void Judge()
        {
            if (state != "start") return;
            var f = Checks.Folder(folder.Text.Trim().TrimEnd('\\'));
            folderFinding.Text = Line(f);
            folderFinding.ForeColor = Shade(f.Level);
            bool ok = f.Level != Level.Bad && computer != null;
            if (computer == null)
            {
                findings.Text = "正在检查电脑…";
                findings.ForeColor = Soft;
            }
            else
            {
                findings.Text = string.Join("\r\n", computer.Select(Line));
                var worst = computer.Max(x => x.Level);
                findings.ForeColor = Shade(worst);
                ok &= worst != Level.Bad;
            }
            main.Enabled = ok;
            main.BackColor = ok ? Green : Color.FromArgb(0xB9, 0xC4, 0xBF);
        }

        public void SetComputer(List<Finding> found) { computer = found; Judge(); }

        bool AskStop()
        {
            return MessageBox.Show(this, "要停止安装吗？\n\n已经下载的部分会保留，下次接着装。", Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes;
        }

        string Root { get { return folder.Text.Trim().TrimEnd('\\'); } }

        void MainClick()
        {
            if (state == "done")
            {
                Process.Start(new ProcessStartInfo(Path.Combine(Root, @".venv\Scripts\pythonw.exe"), "\"" + Path.Combine(Root, @"app\main.py") + "\"")
                { UseShellExecute = false, WorkingDirectory = Path.Combine(Root, "app") });
                Close();
                return;
            }
            cancelled = false;
            ShowPage("work");
            Progress(0, "正在准备", "");
            SetThreadExecutionState(0x80000001);  // stay awake
            var root = Root;
            new Thread(delegate() { Work(root); }) { IsBackground = true }.Start();
        }

        void SecondClick()
        {
            if (state == "work") { if (AskStop() && state == "work") { cancelled = true; if (job != null) job.Kill(); Finish(null); } }
            else if (state == "failed")
            {
                var log = Path.Combine(Root, "install.log");
                if (File.Exists(log)) Process.Start("notepad.exe", "\"" + log + "\"");
                else MessageBox.Show(this, "还没有日志。", Text);
            }
            else Close();
        }

        public void Progress(double frac, string title, string text)
        {
            bar.Value = Math.Max(0, Math.Min(10000, (int)(frac * 10000)));
            detail.Text = title + "\r\n" + text;
        }

        void Finish(string error)
        {
            SetThreadExecutionState(0x80000000);
            if (cancelled) { ShowPage("start"); return; }
            ShowPage(error == null ? "done" : "failed");
            if (error != null) detail.Text = error;
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Activate();
        }

        void Work(string root)
        {
            string error;
            try
            {
                Payload.Extract(root, delegate(double f) { Post(delegate { if (state == "work") Progress(0, "正在解压", (int)(f * 100) + "%"); }); });
                error = cancelled ? null : Install(root);
            }
            catch (Exception e)
            {
                error = e is IOException || e is UnauthorizedAccessException
                    ? "文件写不进去：" + e.Message + "\r\n\r\n如果“课堂视频转文字”正开着，请先关掉它；也可能是被杀毒软件拦住了。"
                    : "出现意外错误：" + e.Message;
            }
            if (!cancelled) Post(delegate { if (!cancelled) Finish(error); });
        }

        /// <summary>Runs install.py and shows what it reports. Returns null when all went well.</summary>
        string Install(string root)
        {
            var info = new ProcessStartInfo(Path.Combine(root, @"python\python.exe"), "-I -X utf8 -u \"" + Path.Combine(root, @"setup\install.py") + "\"")
            { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8, WorkingDirectory = root };
            string error = "安装程序意外退出了，点“重试”会接着装。";
            job = new Job();
            using (var p = Process.Start(info))
            {
                job.Add(p);
                var json = new JavaScriptSerializer();
                string line;
                while ((line = p.StandardOutput.ReadLine()) != null)
                {
                    if (!line.StartsWith("@@")) continue;
                    var m = json.Deserialize<Dictionary<string, object>>(line.Substring(2));
                    if (m.ContainsKey("done")) error = null;
                    else if (m.ContainsKey("error")) error = (string)m["error"];
                    else
                    {
                        double frac = Convert.ToDouble(m["frac"], CultureInfo.InvariantCulture);
                        string title = (string)m["title"], text = (string)m["detail"];
                        Post(delegate { if (state == "work") Progress(frac, title, text); });
                    }
                }
                p.WaitForExit();
            }
            return error;
        }
    }

    public static class Program
    {
        [STAThread]
        public static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            bool first;
            using (new Mutex(true, @"Local\LectureTranscriberSetup", out first))
            {
                if (first) Application.Run(new SetupForm());
                else MessageBox.Show("安装程序已经打开了。", "课堂视频转文字");
            }
        }
    }
}
