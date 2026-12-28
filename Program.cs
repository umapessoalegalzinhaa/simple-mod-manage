using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

namespace SimpleModManager;

internal static class Program
{
    public const string AppName = "ModManager";
    public const string AppVersion = "1.0.0";
    public const string GorillaTagAppId = "1533390";
    public const string BepInExRepo = "BepInEx/BepInEx";
    public const string GorillaLibRepo = "GorillaTagModdingHub/GorillaLibrary";

    public static string GetLatestReleaseApiUrl(string repo)
    {
        return string.Concat("https://", "api", ".", "github", ".", "com", "/repos/", repo, "/releases/latest");
    }

    public static readonly string AppDataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), AppName);
    public static readonly string BackupRoot = Path.Combine(AppDataDir, "Backups");
    public static readonly string LogRoot = Path.Combine(AppDataDir, "Logs");
    public static readonly string SettingsFile = Path.Combine(AppDataDir, "settings.json");

    [STAThread]
    static void Main()
    {
        ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12;
        Directory.CreateDirectory(AppDataDir);
        Directory.CreateDirectory(BackupRoot);
        Directory.CreateDirectory(LogRoot);

        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new MainForm());
    }
}
[DataContract]
public class GitHubRelease
{
    [DataMember(Name = "tag_name")]
    public string? TagName { get; set; }

    [DataMember(Name = "assets")]
    public List<GitHubAsset>? Assets { get; set; }
}

[DataContract]
public class GitHubAsset
{
    [DataMember(Name = "name")]
    public string? Name { get; set; }

    [DataMember(Name = "browser_download_url")]
    public string? BrowserDownloadUrl { get; set; }
}

[DataContract]
public class AppSettings
{
    [DataMember]
    public string? GameDir { get; set; }

    [DataMember]
    public Dictionary<string, string> InstalledVersions { get; set; } = new();

    public static AppSettings Load()
    {
        try
        {
            if (File.Exists(Program.SettingsFile))
            {
                using var fs = File.OpenRead(Program.SettingsFile);
                var ser = new DataContractJsonSerializer(typeof(AppSettings));
                var loaded = ser.ReadObject(fs) as AppSettings;
                if (loaded != null)
                {
                    loaded.InstalledVersions ??= new Dictionary<string, string>();
                    return loaded;
                }
            }
        }
        catch { }
        return new AppSettings();
    }

    public void Save()
    {
        using var fs = File.Create(Program.SettingsFile);
        var ser = new DataContractJsonSerializer(typeof(AppSettings));
        ser.WriteObject(fs, this);
    }
}
public static class GameService
{
    private static readonly HttpClient Http = new();

    static GameService()
    {
        Http.DefaultRequestHeaders.UserAgent.ParseAdd($"{Program.AppName}/{Program.AppVersion}");
        Http.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
    }

    public static string? DetectGorillaTag()
    {
        var roots = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var regKeys = new List<string> { @"Software\Valve\Steam", @"SOFTWARE\WOW6432Node\Valve\Steam", @"SOFTWARE\Valve\Steam" };

        foreach (var path in regKeys)
        {
            try
            {
                using var key = Registry.CurrentUser.OpenSubKey(path) ?? Registry.LocalMachine.OpenSubKey(path);
                var val = key?.GetValue("SteamPath")?.ToString() ?? key?.GetValue("InstallPath")?.ToString();
                if (!string.IsNullOrWhiteSpace(val) && Directory.Exists(val))
                    roots.Add(Path.GetFullPath(val));
            }
            catch { }
        }

        var defaults = new List<string> { @"C:\Program Files (x86)\Steam", @"C:\Program Files\Steam", @"C:\Steam", @"D:\Steam" };
        foreach (var d in defaults)
            if (Directory.Exists(d)) roots.Add(Path.GetFullPath(d));

        var libraries = new HashSet<string>(roots, StringComparer.OrdinalIgnoreCase);
        foreach (var root in roots)
        {
            var vdf = Path.Combine(root, "steamapps", "libraryfolders.vdf");
            if (!File.Exists(vdf)) continue;
            var content = File.ReadAllText(vdf);
            foreach (Match m in Regex.Matches(content, "\"path\"\\s*\"([^\"]+)\"", RegexOptions.IgnoreCase))
            {
                var lib = m.Groups[1].Value.Replace(@"\\", @"\");
                if (Directory.Exists(lib)) libraries.Add(Path.GetFullPath(lib));
            }
        }

        foreach (var lib in libraries)
        {
            var gameDir = Path.Combine(lib, "steamapps", "common", "Gorilla Tag");
            if (File.Exists(Path.Combine(gameDir, "Gorilla Tag.exe")))
                return gameDir;
        }
        return null;
    }

    public static string CreateBackup(string gameDir, string label = "snapshot")
    {
        var stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss");
        var backupDir = Path.Combine(Program.BackupRoot, $"{stamp}-{label}");
        Directory.CreateDirectory(backupDir);

        var bepinex = Path.Combine(gameDir, "BepInEx");
        if (Directory.Exists(bepinex))
            CopyDirectory(bepinex, Path.Combine(backupDir, "BepInEx"));

        var filesToBackup = new List<string> { "winhttp.dll", "doorstop_config.ini", "BepInEx.cfg" };
        foreach (var file in filesToBackup)
        {
            var src = Path.Combine(gameDir, file);
            if (File.Exists(src)) File.Copy(src, Path.Combine(backupDir, file), true);
        }
        return backupDir;
    }

    private static void CopyDirectory(string sourceDir, string targetDir)
    {
        Directory.CreateDirectory(targetDir);
        foreach (var file in Directory.GetFiles(sourceDir))
            File.Copy(file, Path.Combine(targetDir, Path.GetFileName(file)), true);
        foreach (var dir in Directory.GetDirectories(sourceDir))
            CopyDirectory(dir, Path.Combine(targetDir, Path.GetFileName(dir)));
    }
    private static void ExtractZipOverwrite(string zipPath, string destDir)
    {
        using var archive = ZipFile.OpenRead(zipPath);
        foreach (var entry in archive.Entries)
        {
            var fullDestPath = Path.GetFullPath(Path.Combine(destDir, entry.FullName));
            if (!fullDestPath.StartsWith(Path.GetFullPath(destDir), StringComparison.OrdinalIgnoreCase))
                continue;

            if (string.IsNullOrEmpty(entry.Name))
            {
                Directory.CreateDirectory(fullDestPath);
                continue;
            }

            var parent = Path.GetDirectoryName(fullDestPath);
            if (!string.IsNullOrEmpty(parent))
                Directory.CreateDirectory(parent);

            entry.ExtractToFile(fullDestPath, true);
        }
    }

    private static async Task<GitHubRelease> FetchLatestReleaseAsync(string repo)
    {
        var json = await Http.GetStringAsync(Program.GetLatestReleaseApiUrl(repo));
        using var ms = new MemoryStream(Encoding.UTF8.GetBytes(json));
        var ser = new DataContractJsonSerializer(typeof(GitHubRelease));
        return (ser.ReadObject(ms) as GitHubRelease) ?? throw new Exception("Invalid GitHub API response.");
    }

    public static async Task<string> InstallBepInExAsync(string gameDir, IProgress<int> progress)
    {
        var release = await FetchLatestReleaseAsync(Program.BepInExRepo);
        var tag = release.TagName ?? "latest";

        string? downloadUrl = null;
        if (release.Assets != null)
        {
            foreach (var asset in release.Assets)
            {
                var name = asset.Name ?? "";
                if (Regex.IsMatch(name, @"bepinex.*win_x64.*\.zip$", RegexOptions.IgnoreCase))
                {
                    downloadUrl = asset.BrowserDownloadUrl;
                    break;
                }
            }
        }
        if (string.IsNullOrEmpty(downloadUrl))
            throw new Exception("Compatible BepInEx win_x64 release not found.");

        var tempZip = Path.Combine(Path.GetTempPath(), $"bepinex-{Guid.NewGuid()}.zip");
        try
        {
            await DownloadFileAsync(downloadUrl!, tempZip, progress);
            CreateBackup(gameDir, "before-bepinex");
            ExtractZipOverwrite(tempZip, gameDir);
        }
        finally
        {
            if (File.Exists(tempZip)) File.Delete(tempZip);
        }

        return tag;
    }
    public static async Task<string> InstallGorillaLibraryAsync(string gameDir, IProgress<int> progress)
    {
        if (!File.Exists(Path.Combine(gameDir, "BepInEx", "core", "BepInEx.dll")))
            throw new Exception("Install BepInEx first.");

        var release = await FetchLatestReleaseAsync(Program.GorillaLibRepo);
        var tag = release.TagName ?? "latest";

        var assetsToDownload = new List<GitHubAsset>();
        if (release.Assets != null)
        {
            var zipAsset = release.Assets.FirstOrDefault(a => (a.Name ?? "").EndsWith(".zip", StringComparison.OrdinalIgnoreCase));
            if (zipAsset != null)
            {
                assetsToDownload.Add(zipAsset);
            }
            else
            {
                assetsToDownload.AddRange(release.Assets.Where(a => (a.Name ?? "").EndsWith(".dll", StringComparison.OrdinalIgnoreCase)));
            }
        }

        if (assetsToDownload.Count == 0)
            throw new Exception("GorillaLibrary release assets not found.");

        CreateBackup(gameDir, "before-gorillalibrary");
        var pluginsDir = Path.Combine(gameDir, "BepInEx", "plugins");
        Directory.CreateDirectory(pluginsDir);

        foreach (var asset in assetsToDownload)
        {
            var fileName = asset.Name ?? "plugin.dll";
            var url = asset.BrowserDownloadUrl ?? "";
            var tempFile = Path.Combine(Path.GetTempPath(), $"{Guid.NewGuid()}-{fileName}");
            try
            {
                await DownloadFileAsync(url, tempFile, progress);
                if (tempFile.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
                    ExtractZipOverwrite(tempFile, gameDir);
                else
                    File.Copy(tempFile, Path.Combine(pluginsDir, fileName), true);
            }
            finally
            {
                if (File.Exists(tempFile)) File.Delete(tempFile);
            }
        }

        return tag;
    }

    private static async Task DownloadFileAsync(string url, string dest, IProgress<int> progress)
    {
        using var res = await Http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead);
        res.EnsureSuccessStatusCode();
        var total = res.Content.Headers.ContentLength ?? -1L;
        using var stream = await res.Content.ReadAsStreamAsync();
        using var file = File.Create(dest);

        var buffer = new byte[81920];
        long readTotal = 0;
        int read;
        while ((read = await stream.ReadAsync(buffer, 0, buffer.Length)) > 0)
        {
            await file.WriteAsync(buffer, 0, read);
            readTotal += read;
            if (total > 0) progress.Report((int)(readTotal * 100 / total));
        }
        progress.Report(100);
    }
}
public class MainForm : Form
{
    private readonly Color BgColor = Color.FromArgb(17, 19, 27);
    private readonly Color SidebarColor = Color.FromArgb(21, 24, 36);
    private readonly Color PanelColor = Color.FromArgb(26, 29, 42);
    private readonly Color Panel2Color = Color.FromArgb(34, 38, 56);
    private readonly Color PurpleColor = Color.FromArgb(139, 92, 246);
    private readonly Color GreenColor = Color.FromArgb(34, 197, 94);
    private readonly Color RedColor = Color.FromArgb(239, 68, 68);
    private readonly Color TextColor = Color.FromArgb(242, 243, 248);
    private readonly Color MutedColor = Color.FromArgb(162, 168, 189);

    private readonly AppSettings settings;
    private string? gameDir;
    private Panel contentPanel = null!;
    private Label titleLabel = null!;
    private Label subtitleLabel = null!;
    private Label statusLabel = null!;
    private readonly Dictionary<string, Button> navButtons = new();

    public MainForm()
    {
        settings = AppSettings.Load();
        if (!string.IsNullOrEmpty(settings.GameDir) && File.Exists(Path.Combine(settings.GameDir, "Gorilla Tag.exe")))
        {
            gameDir = settings.GameDir;
        }
        else
        {
            gameDir = GameService.DetectGorillaTag();
            if (gameDir != null)
            {
                settings.GameDir = gameDir;
                settings.Save();
            }
        }

        Text = $"{Program.AppName} — Gorilla Tag";
        Size = new Size(1060, 680);
        MinimumSize = new Size(920, 600);
        BackColor = BgColor;
        ForeColor = TextColor;
        StartPosition = FormStartPosition.CenterScreen;

        BuildUI();
        ShowPage("home");
    }

    private void BuildUI()
    {
        var sidebar = new Panel { Dock = DockStyle.Left, Width = 210, BackColor = SidebarColor };
        var brand = new Label
        {
            Text = "◈ MODMANAGER\n    GORILLA TAG",
            Font = new Font("Segoe UI", 11, FontStyle.Bold),
            ForeColor = TextColor,
            Location = new Point(20, 25),
            AutoSize = true
        };
        sidebar.Controls.Add(brand);

        var items = new List<(string key, string label)>
        {
            ("home", "⌂  Home"),
            ("mods", "▦  Mods"),
            ("installer", "⬇  Installer"),
            ("play", "▶  Play"),
            ("settings", "⚙  Settings")
        };

        int y = 100;
        foreach (var (key, label) in items)
        {
            var btn = new Button
            {
                Text = label,
                Location = new Point(12, y),
                Size = new Size(186, 42),
                FlatStyle = FlatStyle.Flat,
                BackColor = SidebarColor,
                ForeColor = MutedColor,
                Font = new Font("Segoe UI", 10, FontStyle.Bold),
                TextAlign = ContentAlignment.MiddleLeft,
                Padding = new Padding(12, 0, 0, 0),
                Cursor = Cursors.Hand
            };
            btn.FlatAppearance.BorderSize = 0;
            btn.Click += (_, _) => ShowPage(key);
            sidebar.Controls.Add(btn);
            navButtons[key] = btn;
            y += 48;
        }

        var footer = new Panel { Dock = DockStyle.Bottom, Height = 30, BackColor = SidebarColor };
        statusLabel = new Label { Text = "Ready", ForeColor = MutedColor, Location = new Point(15, 7), AutoSize = true, Font = new Font("Segoe UI", 8.5f) };
        footer.Controls.Add(statusLabel);

        var header = new Panel { Dock = DockStyle.Top, Height = 75, BackColor = BgColor };
        titleLabel = new Label { Text = "Home", Font = new Font("Segoe UI", 18, FontStyle.Bold), ForeColor = TextColor, Location = new Point(25, 15), AutoSize = true };
        subtitleLabel = new Label { Text = "", Font = new Font("Segoe UI", 9.5f), ForeColor = MutedColor, Location = new Point(27, 48), AutoSize = true };
        header.Controls.Add(titleLabel);
        header.Controls.Add(subtitleLabel);

        contentPanel = new Panel { Dock = DockStyle.Fill, BackColor = BgColor, AutoScroll = true };

        Controls.Add(contentPanel);
        Controls.Add(header);
        Controls.Add(footer);
        Controls.Add(sidebar);
    }

    private Button MakeBtn(string text, Point loc, int width, Color bg, EventHandler onClick)
    {
        var btn = new Button
        {
            Text = text,
            Location = loc,
            Size = new Size(width, 36),
            FlatStyle = FlatStyle.Flat,
            BackColor = bg,
            ForeColor = Color.White,
            Font = new Font("Segoe UI", 9, FontStyle.Bold),
            Cursor = Cursors.Hand
        };
        btn.FlatAppearance.BorderSize = 0;
        btn.Click += onClick;
        return btn;
    }
    private void ShowPage(string page)
    {
        contentPanel.Controls.Clear();
        foreach (var kv in navButtons)
        {
            kv.Value.BackColor = kv.Key == page ? Color.FromArgb(48, 38, 77) : SidebarColor;
            kv.Value.ForeColor = kv.Key == page ? TextColor : MutedColor;
        }

        switch (page)
        {
            case "home":
                titleLabel.Text = "Home";
                subtitleLabel.Text = "Overview of your game installation";
                RenderHome();
                break;
            case "mods":
                titleLabel.Text = "Mod Manager";
                subtitleLabel.Text = "Drag & drop .dll plugins into the list or toggle them";
                RenderMods();
                break;
            case "installer":
                titleLabel.Text = "Installer";
                subtitleLabel.Text = "Install BepInEx & GorillaLibrary from official GitHub releases";
                RenderInstaller();
                break;
            case "play":
                titleLabel.Text = "Play";
                subtitleLabel.Text = "Launch Gorilla Tag via Steam";
                RenderPlay();
                break;
            case "settings":
                titleLabel.Text = "Settings";
                subtitleLabel.Text = "Manage installation path and backups";
                RenderSettings();
                break;
        }
    }

    private void RenderHome()
    {
        bool bepOk = gameDir != null && File.Exists(Path.Combine(gameDir, "BepInEx", "core", "BepInEx.dll"));
        int modCount = 0;
        if (gameDir != null && Directory.Exists(Path.Combine(gameDir, "BepInEx", "plugins")))
            modCount = Directory.GetFiles(Path.Combine(gameDir, "BepInEx", "plugins"), "*.dll*", SearchOption.AllDirectories).Length;

        var info = new Panel { Location = new Point(25, 10), Size = new Size(760, 160), BackColor = PanelColor };
        info.Controls.Add(new Label { Text = $"Gorilla Tag: {(gameDir != null ? "Found" : "Not Found")}", Font = new Font("Segoe UI", 12, FontStyle.Bold), ForeColor = gameDir != null ? GreenColor : RedColor, Location = new Point(20, 20), AutoSize = true });
        info.Controls.Add(new Label { Text = $"BepInEx: {(bepOk ? "Installed" : "Not Installed")}   |   Plugins Detected: {modCount}", Font = new Font("Segoe UI", 10), ForeColor = TextColor, Location = new Point(20, 52), AutoSize = true });
        info.Controls.Add(new Label { Text = $"Path: {gameDir ?? "Not detected"}", Font = new Font("Segoe UI", 9), ForeColor = MutedColor, Location = new Point(20, 82), AutoSize = true });

        info.Controls.Add(MakeBtn("Refresh Detection", new Point(20, 112), 160, PurpleColor, (_, _) =>
        {
            gameDir = GameService.DetectGorillaTag();
            if (gameDir != null)
            {
                settings.GameDir = gameDir;
                settings.Save();
                statusLabel.Text = "Gorilla Tag detected";
            }
            ShowPage("home");
        }));

        info.Controls.Add(MakeBtn("Open Game Folder", new Point(190, 112), 160, Panel2Color, (_, _) =>
        {
            if (gameDir != null) Process.Start("explorer.exe", gameDir);
        }));

        contentPanel.Controls.Add(info);
    }

    private void RenderMods()
    {
        if (gameDir == null)
        {
            MessageBox.Show("Select Gorilla Tag folder in Settings first.");
            return;
        }

        var pluginsDir = Path.Combine(gameDir, "BepInEx", "plugins");
        Directory.CreateDirectory(pluginsDir);

        var list = new ListView
        {
            Location = new Point(25, 55),
            Size = new Size(760, 420),
            View = View.Details,
            FullRowSelect = true,
            BackColor = Panel2Color,
            ForeColor = TextColor,
            BorderStyle = BorderStyle.None,
            AllowDrop = true
        };
        list.Columns.Add("Plugin File", 480);
        list.Columns.Add("Status", 240);

        void RefreshList()
        {
            list.Items.Clear();
            foreach (var f in Directory.GetFiles(pluginsDir, "*.dll*", SearchOption.AllDirectories))
            {
                var name = Path.GetFileName(f);
                bool disabled = name.EndsWith(".disabled", StringComparison.OrdinalIgnoreCase);
                var item = new ListViewItem(name) { Tag = f };
                item.SubItems.Add(disabled ? "Disabled" : "Enabled");
                list.Items.Add(item);
            }
        }
        RefreshList();

        list.DragEnter += (_, e) =>
        {
            if (e.Data?.GetDataPresent(DataFormats.FileDrop) == true)
                e.Effect = DragDropEffects.Copy;
        };
        list.DragDrop += (_, e) =>
        {
            if (e.Data?.GetData(DataFormats.FileDrop) is IEnumerable<string> files)
            {
                foreach (var f in files.Where(x => x.EndsWith(".dll", StringComparison.OrdinalIgnoreCase)))
                    File.Copy(f, Path.Combine(pluginsDir, Path.GetFileName(f)), true);
                RefreshList();
                statusLabel.Text = "Plugin(s) imported";
            }
        };

        contentPanel.Controls.Add(MakeBtn("+ Import DLL(s)", new Point(25, 10), 150, PurpleColor, (_, _) =>
        {
            using var ofd = new OpenFileDialog { Filter = "DLL Files (*.dll)|*.dll", Multiselect = true };
            if (ofd.ShowDialog() == DialogResult.OK)
            {
                foreach (var f in ofd.FileNames)
                    File.Copy(f, Path.Combine(pluginsDir, Path.GetFileName(f)), true);
                RefreshList();
                statusLabel.Text = "Plugin(s) imported";
            }
        }));

        contentPanel.Controls.Add(MakeBtn("Enable / Disable", new Point(185, 10), 150, Panel2Color, (_, _) =>
        {
            if (list.SelectedItems.Count == 0) return;
            var path = (string)list.SelectedItems[0].Tag!;
            var target = path.EndsWith(".disabled", StringComparison.OrdinalIgnoreCase)
                ? path.Substring(0, path.Length - 9)
                : path + ".disabled";
            File.Move(path, target);
            RefreshList();
        }));

        contentPanel.Controls.Add(MakeBtn("Remove", new Point(345, 10), 120, RedColor, (_, _) =>
        {
            if (list.SelectedItems.Count == 0) return;
            var path = (string)list.SelectedItems[0].Tag!;
            File.Delete(path);
            RefreshList();
        }));

        contentPanel.Controls.Add(list);
    }

    private void RenderInstaller()
    {
        if (gameDir == null)
        {
            MessageBox.Show("Select Gorilla Tag folder in Settings first.");
            return;
        }

        var bar = new ProgressBar { Location = new Point(25, 175), Size = new Size(760, 24) };
        var progress = new Progress<int>(v => bar.Value = Math.Min(100, Math.Max(0, v)));

        contentPanel.Controls.Add(MakeBtn("Install / Update BepInEx x64", new Point(25, 20), 260, PurpleColor, async (_, _) =>
        {
            try
            {
                statusLabel.Text = "Downloading BepInEx...";
                var ver = await GameService.InstallBepInExAsync(gameDir, progress);
                settings.InstalledVersions["BepInEx"] = ver;
                settings.Save();
                statusLabel.Text = $"BepInEx {ver} installed!";
                MessageBox.Show($"BepInEx ({ver}) installed successfully!");
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, "Error");
            }
        }));

        contentPanel.Controls.Add(MakeBtn("Install / Update GorillaLibrary", new Point(25, 75), 260, PurpleColor, async (_, _) =>
        {
            try
            {
                statusLabel.Text = "Downloading GorillaLibrary...";
                var ver = await GameService.InstallGorillaLibraryAsync(gameDir, progress);
                settings.InstalledVersions["GorillaLibrary"] = ver;
                settings.Save();
                statusLabel.Text = $"GorillaLibrary {ver} installed!";
                MessageBox.Show($"GorillaLibrary ({ver}) installed successfully!");
            }
            catch (Exception ex)
            {
                MessageBox.Show(ex.Message, "Error");
            }
        }));

        contentPanel.Controls.Add(bar);
    }

    private void RenderPlay()
    {
        contentPanel.Controls.Add(MakeBtn("▶ Launch Gorilla Tag on Steam", new Point(25, 20), 260, GreenColor, (_, _) =>
        {
            Process.Start(new ProcessStartInfo($"steam://run/{Program.GorillaTagAppId}") { UseShellExecute = true });
            statusLabel.Text = "Launch sent to Steam";
        }));
    }

    private void RenderSettings()
    {
        var txt = new TextBox { Text = gameDir ?? "", Location = new Point(25, 20), Width = 540, BackColor = Panel2Color, ForeColor = TextColor };
        contentPanel.Controls.Add(txt);
        contentPanel.Controls.Add(MakeBtn("Browse...", new Point(575, 17), 100, Panel2Color, (_, _) =>
        {
            using var fbd = new FolderBrowserDialog();
            if (fbd.ShowDialog() == DialogResult.OK) txt.Text = fbd.SelectedPath;
        }));
        contentPanel.Controls.Add(MakeBtn("Save Path", new Point(685, 17), 100, PurpleColor, (_, _) =>
        {
            if (File.Exists(Path.Combine(txt.Text, "Gorilla Tag.exe")))
            {
                gameDir = txt.Text;
                settings.GameDir = gameDir;
                settings.Save();
                statusLabel.Text = "Path saved";
                MessageBox.Show("Game folder saved!");
            }
            else
            {
                MessageBox.Show("Gorilla Tag.exe not found in that folder.");
            }
        }));

        contentPanel.Controls.Add(MakeBtn("Open Backups Folder", new Point(25, 75), 180, Panel2Color, (_, _) => Process.Start("explorer.exe", Program.BackupRoot)));
    }
}
