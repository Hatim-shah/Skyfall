using System;
using System.IO;
using System.Diagnostics;
using System.Net;
using System.Collections.Generic;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Speech.Recognition;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Forms = System.Windows.Forms;

class PanelApp {
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr hwnd,int id,uint modifiers,uint vk);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr hwnd,int id);
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    readonly Window win = (Window)XamlReader.Load(Resource("Panel.xaml"));
    readonly Forms.NotifyIcon tray = new Forms.NotifyIcon();
    readonly DispatcherTimer timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(40) };
    readonly Stopwatch watch = new Stopwatch();
    readonly Window orb = new Window { WindowStyle=WindowStyle.None, AllowsTransparency=true,
        Background=Brushes.Transparent, Topmost=true, ShowInTaskbar=false, ShowActivated=false,
        ResizeMode=ResizeMode.NoResize, SizeToContent=SizeToContent.WidthAndHeight };
    readonly TextBlock badge = new TextBlock { Foreground=Brushes.White, Margin=new Thickness(10,4,10,5) };
    string mode;
    bool busy, cancelled, closing, orbPlaced, orbDragging, orbMoved;
    Point orbGrab;
    Process brain, client;
    SpeechRecognitionEngine voice;
    static Stream Resource(string name) { return Assembly.GetExecutingAssembly().GetManifestResourceStream(name); }
    T Find<T>(string name) where T:class { return (T)win.FindName(name); }
    Button B(string name) { return Find<Button>(name); }
    TextBlock Label(string name) { return Find<TextBlock>(name); }
    TextBox Prompt { get { return Find<TextBox>("Prompt"); } }
    void Reveal() { win.Show(); win.Activate(); Prompt.Focus(); }
    void State(string value) {

        Label("Status").Text = "●  " + value;
        badge.Text = "●  " + value;
        if (busy || voice != null) { if (!orb.IsVisible) ShowOrb(); }
        else orb.Hide();
    }
    void Mode(string selected) {
        mode = selected;
        foreach (string name in new[]{"Preview","Live","Guide"}) {
            bool active = name == selected;
            B(name).Background = active ? new SolidColorBrush(Color.FromRgb(48,63,84)) : Brushes.Transparent;
            B(name).FontWeight = active ? FontWeights.SemiBold : FontWeights.Normal;
        }
        Label("Detail").Text = selected=="Live" ? "Opens apps and acts in the background. Esc twice stops a task."
            : selected=="Guide" ? "Explains the steps without controlling your computer."
            : "Plans actions without clicking, typing or opening apps.";
    }
    void Log(string line) {
        var steps = Label("Steps");
        steps.Text += (steps.Text.Length==0 ? "" : "\n") + line;
        Find<ScrollViewer>("Scroll").ScrollToEnd();
    }
    void Stop() {
        cancelled = true;
        if (voice != null) voice.RecognizeAsyncCancel();
        Kill(client); Kill(brain);
    }
    static void Kill(Process p) {
        if (p==null) return;
        try { if (!p.HasExited) p.Kill(); } catch (InvalidOperationException) {}
    }
    void Dictate() {
        Reveal();
        if (busy) return;
        if (voice != null) { voice.RecognizeAsyncStop(); return; }
        try {
            voice = new SpeechRecognitionEngine();
            voice.LoadGrammar(new DictationGrammar());
            voice.SetInputToDefaultAudioDevice();
            voice.InitialSilenceTimeout = TimeSpan.FromSeconds(8);
            voice.RecognizeCompleted += (s,e) => win.Dispatcher.BeginInvoke(new Action(delegate {
                if (closing) return;
                voice.Dispose(); voice=null;
                B("Send").IsEnabled=true;
                B("Stop").Visibility=Visibility.Collapsed;
                State("Ready");
                if (e.Cancelled || cancelled) return;
                if (e.Error != null || e.Result==null) { Label("Steps").Text="I didn’t catch that. Try again or type a request."; return; }
                Prompt.Text=e.Result.Text;
                Prompt.CaretIndex=Prompt.Text.Length;
                if(e.Result.Confidence >= .75) Run();
                else Label("Steps").Text="Check the transcript and press Enter to run it.";
            }));
            cancelled=false;
            voice.RecognizeAsync(RecognizeMode.Single);
            B("Send").IsEnabled=false;
            B("Stop").Visibility=Visibility.Visible;
            State("Listening");
        } catch(Exception ex) {
            if (voice!=null) voice.Dispose();
            voice=null; State("Ready");
            Label("Steps").Text="Check Windows speech language and microphone access. " + ex.Message;
        }
    }
    // Only launch known programs from fixed locations. Never execute the prompt as a shell command.
    static string Local(string task) {
        var m=Regex.Match(task,@"^(?:please\s+)?(?:open|launch|start)\s+(?:the\s+)?(google chrome|chrome|notepad|calculator|edge|microsoft edge|file explorer|paint)(?:\s+please)?[.!?]*$",RegexOptions.IgnoreCase);
        if (!m.Success) return null;
        switch(m.Groups[1].Value.ToLowerInvariant()) {
            case "notepad": return Path.Combine(Environment.SystemDirectory,"notepad.exe");
            case "calculator": return Path.Combine(Environment.SystemDirectory,"calc.exe");
            case "paint": return Path.Combine(Environment.SystemDirectory,"mspaint.exe");
            case "file explorer": return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe");
        }
        string relative=m.Groups[1].Value.ToLowerInvariant().Contains("edge")
            ? @"Microsoft\Edge\Application\msedge.exe" : @"Google\Chrome\Application\chrome.exe";
        foreach(var folder in new[]{Environment.SpecialFolder.ProgramFiles,Environment.SpecialFolder.ProgramFilesX86,Environment.SpecialFolder.LocalApplicationData}) {
            var path=Path.Combine(Environment.GetFolderPath(folder),relative);
            if(File.Exists(path)) return path;
        }
        throw new FileNotFoundException("I couldn’t find that browser. Check that it’s installed.");
    }
    const string PlanSpec=@"^(chatgpt|codex|gemini-plan|gemini-cli)(:[a-zA-Z0-9._/+-]+)?$";
    static bool IsPlan(string vendor) { return vendor=="chatgpt"||vendor=="codex"||vendor=="gemini-plan"||vendor=="gemini-cli"; }
    sealed class ModeOption {
        public readonly string Label, Vendor, DefaultModel, KeyAccount, Hint;
        public ModeOption(string label,string vendor,string model,string key,string hint) {
            Label=label; Vendor=vendor; DefaultModel=model; KeyAccount=key; Hint=hint;
        }
    }
    // The same provider menu as the app: API key providers, local Ollama, the
    // subscription plans (no API key) and the scripted Demo model.
    static readonly ModeOption[] Providers = {
        new ModeOption("OpenRouter · API key","openrouter","google/gemini-3.1-flash-lite","OPENROUTER_API_KEY","One key for many models: openrouter.ai/keys"),
        new ModeOption("OpenAI · API key","openai","gpt-6-luna","OPENAI_API_KEY","platform.openai.com/api-keys"),
        new ModeOption("Anthropic · API key","anthropic","claude-haiku-5-5","ANTHROPIC_API_KEY","console.anthropic.com/settings/keys"),
        new ModeOption("Gemini · API key","gemini","gemini-3.1-flash-lite","GEMINI_API_KEY","aistudio.google.com/apikey"),
        new ModeOption("DeepSeek · API key","deepseek","deepseek-flash","DEEPSEEK_API_KEY","platform.deepseek.com/api_keys"),
        new ModeOption("Local · Ollama, no key","ollama","qwen2.5vl:7b",null,"Runs on this PC with Ollama, no key needed"),
        new ModeOption("ChatGPT plan · subscription, no key","chatgpt","default",null,"Uses your own Codex CLI (codex login), no API key"),
        new ModeOption("Gemini plan · subscription, no key","gemini-plan","default",null,"Uses your own Gemini CLI (gemini), no API key"),
        new ModeOption("Demo · scripted, offline","fake","demo",null,"A scripted model for a first look: no key, no network"),
    };
    ModeOption SelectedMode() {
        int i=Find<ComboBox>("Provider").SelectedIndex;
        return Providers[i<0?0:i];
    }
    string PlannerSpec() {
        var choice=SelectedMode();
        var model=Find<TextBox>("Model").Text.Trim();
        if(IsPlan(choice.Vendor)) return choice.Vendor+":"+((model.Length==0 || model=="default")?"":model);
        return choice.Vendor+":"+(model.Length==0?choice.DefaultModel:model);
    }
    void ModeChanged() {
        var choice=SelectedMode();
        Find<TextBox>("Model").Text=choice.DefaultModel;
        Find<StackPanel>("KeySection").Visibility=choice.KeyAccount==null?Visibility.Collapsed:Visibility.Visible;
        Label("ProviderHint").Text=choice.Hint+(choice.KeyAccount==null?"":" Key stays in memory until you quit; leave it blank to use your environment.");
    }
    void Connect(string command, string name, string package) {
        try {
            // The vendor's own sign-in, in a console window that stays open so the
            // user can finish the browser step. Skyfall never sees the credentials.
            Process.Start(new ProcessStartInfo("cmd.exe","/k "+command) {
                UseShellExecute=true, WorkingDirectory=Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) });
            Label("Steps").Text="Sign in to "+name+" in the window that opened, then choose "+name+
                " plan in Provider and press Enter.";
            State("Ready");
        } catch(Exception ex) {
            Label("Steps").Text="Could not open the "+name+" sign-in. Install it first ("+package+"). "+ex.Message;
        }
    }
    static ProcessStartInfo Hidden(string path,string args) {
        return new ProcessStartInfo(Path.Combine(Root,path),args) {
            UseShellExecute=false, CreateNoWindow=true, WorkingDirectory=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=Encoding.UTF8,StandardErrorEncoding=Encoding.UTF8
        };
    }
    static string Quote(string text) {
        var b=new StringBuilder("\""); int slashes=0;
        foreach(char c in text) {
            if(c=='\\') { slashes++; continue; }
            b.Append('\\',c=='"' ? 2*slashes+1 : slashes).Append(c); slashes=0;
        }
        return b.Append('\\',2*slashes).Append('"').ToString();
    }
    const string NoTarget="Select for screen tasks";
    void RefreshTargets() {
        var box=Find<ComboBox>("Target");
        var prior=box.SelectedItem as string;
        var names=new SortedSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var process in Process.GetProcesses()) using(process) {
            try {
                if(process.MainWindowHandle!=IntPtr.Zero && process.ProcessName!="Skyfall" &&
                   process.ProcessName!="WindowsTerminal") names.Add(process.ProcessName);
            } catch(InvalidOperationException) {} catch(System.ComponentModel.Win32Exception) {}
        }
        box.Items.Clear(); box.Items.Add(NoTarget);
        foreach(string name in names) box.Items.Add(name);
        box.SelectedItem=prior!=null && names.Contains(prior) ? prior : NoTarget;
    }
    async Task Remote(string task) {
        var target=Find<ComboBox>("Target").SelectedItem as string;
        if(String.IsNullOrEmpty(target) || target==NoTarget)
            throw new Exception("Select the app you want me to work in, then press Enter again.");
        var choice=SelectedMode();
        var model=PlannerSpec();
        bool plain=Regex.IsMatch(model,@"^(openai|openrouter|anthropic|gemini|deepseek|ollama|fake):[a-zA-Z0-9._/:+-]+$");
        if(!plain && !Regex.IsMatch(model,PlanSpec))
            throw new Exception("Check the provider and model in Settings.");
        string variable=choice.KeyAccount ?? "", key=Find<PasswordBox>("Secret").Password;
        if(choice.KeyAccount!=null && key.Length==0 && String.IsNullOrEmpty(Environment.GetEnvironmentVariable(variable))) {
            Find<StackPanel>("Options").Visibility=Visibility.Visible;
            throw new Exception("Enter a key, choose a local or Demo model, or connect your ChatGPT or Gemini plan. Press Enter to retry.");
        }
        if(MessageBox.Show(win,"Share windows and accessibility text from "+target+" with "+model+" for this request? "+
            (mode=="Live" ? "Background mode can click and type. " : "No input will be posted. ")+
            "Press Esc twice to stop.", "Skyfall • Screen access",MessageBoxButton.OKCancel,MessageBoxImage.Question,MessageBoxResult.Cancel)!=MessageBoxResult.OK) {
            cancelled=true; return;
        }
        Find<StackPanel>("Options").Visibility=Visibility.Collapsed;
        var portFinder=new TcpListener(IPAddress.Loopback,0);
        portFinder.Start(); int port=((IPEndPoint)portFinder.LocalEndpoint).Port; portFinder.Stop();
        var psi=Hidden(@"brain\python\python.exe","-I -B -m skyfall.cli serve --decider local --port "+port+" --provider "+model);
        if(choice.KeyAccount!=null && key.Length>0) psi.EnvironmentVariables[variable]=key;
        State("Starting"); Log("Starting the local brain");
        brain=Process.Start(psi);
        brain.BeginOutputReadLine(); brain.BeginErrorReadLine();
        for(int n=0;n<150;n++) {
            if(cancelled) return;
            if(brain.HasExited) throw new Exception("The brain couldn’t start. Check the model and installation.");
            using(var socket=new TcpClient()) {
                var connect=socket.ConnectAsync(IPAddress.Loopback,port);
                if(await Task.WhenAny(connect,Task.Delay(150))==connect && !connect.IsFaulted) break;
            }
            if(n==149) throw new Exception("The brain took too long to start.");
            await Task.Delay(60);
        }
        if(cancelled || brain.HasExited) { cancelled=true; return; }
        string args="--brain ws://127.0.0.1:"+port+"/v1/session --mode "+
            (mode=="Live"?"background":mode=="Guide"?"guide":"dry-run")+" --private "+Quote(target)+" --seconds 90 --text "+Quote(task);
        Log("Connected  ·  "+model);
        State(mode=="Live"?"Working":"Planning");
        win.Hide();
        client=Process.Start(Hidden(@"bin\skyfall-windows.exe",args));
        var stdout=client.StandardOutput.ReadToEndAsync();
        var stderr=client.StandardError.ReadToEndAsync();
        await Task.Run(()=>client.WaitForExit());
        string output=await stdout, errors=await stderr;
        if(cancelled) return;
        bool failed=client.ExitCode!=0;
        foreach(var line in (output+"\n"+errors).Split(new[]{'\r','\n'},StringSplitOptions.RemoveEmptyEntries)) {
            if(line.StartsWith("say: ")) Log(line.Substring(5));
            else if(line.StartsWith("stopped:")) cancelled=true;
            else if(line.Contains("ok=false") || line.StartsWith("error:") || line.StartsWith("log:") || line.Contains("no frame")) {
                Log(line); failed=true;
            }
        }
        if(failed) throw new Exception("Task incomplete. Check the details above.");
        if(!cancelled) Log(mode=="Live" ? "Session ended. Check the result in the app." : "Preview complete. No input was sent.");
    }
    async void Run() {
        string task=Prompt.Text.Trim();
        if(busy || voice!=null || task.Length==0) return;
        busy=true; cancelled=false; watch.Restart();
        B("Stop").Visibility=Visibility.Visible;
        B("Mic").IsEnabled=B("Send").IsEnabled=B("Settings").IsEnabled=Prompt.IsEnabled=Find<UniformGrid>("Modes").IsEnabled=false;
        Label("TaskTitle").Text=task; Label("Steps").Text="";
        string result="Done";
        try {
            string path=Local(task);
            if(path!=null) {
                string name=Path.GetFileNameWithoutExtension(path);
                if(mode=="Preview") Log("Would launch "+name+". Nothing was opened.");
                else if(mode=="Guide") Log("Press the Windows key, type "+name+", then press Enter.");
                else {
                    State("Opening"); Log("Found "+name+" on this PC");
                    using(var process=Process.Start(new ProcessStartInfo(path){UseShellExecute=false})) {
                        await Task.Delay(900);
                        if(process.HasExited && process.ExitCode!=0) throw new Exception("Launch failed. Exit code "+process.ExitCode);
                    }
                    Log("✓  Sent the launch request to Windows");
                }
            } else await Remote(task);
            if(!cancelled) Prompt.Clear();
        } catch(Exception ex) {
            result="Needs attention";
            if(!cancelled) Log(ex.Message);
        } finally {
            Kill(client); Kill(brain);
            if(client!=null) client.Dispose();
            if(brain!=null) brain.Dispose();
            brain=client=null;
            busy=false; watch.Stop();
            if(!closing) {
                B("Stop").Visibility=Visibility.Collapsed;
                B("Mic").IsEnabled=B("Send").IsEnabled=B("Settings").IsEnabled=Prompt.IsEnabled=Find<UniformGrid>("Modes").IsEnabled=true;
                State(cancelled?"Stopped":result);
                if(!win.IsVisible) win.Show();
                Prompt.Focus();
            }
        }
    }
    Point CursorDip() {
        var cursor=Forms.Cursor.Position;
        var source=PresentationSource.FromVisual(win) ?? PresentationSource.FromVisual(orb);
        if(source==null || source.CompositionTarget==null) return new Point(cursor.X,cursor.Y);
        return source.CompositionTarget.TransformFromDevice.Transform(new Point(cursor.X,cursor.Y));
    }
    void ShowOrb() {
        if(!orbPlaced) {
            orb.Show(); orb.UpdateLayout();
            var bounds=SystemParameters.WorkArea;
            var point=CursorDip();
            orb.Left=Math.Max(bounds.Left,Math.Min(bounds.Right-orb.ActualWidth,point.X+18));
            orb.Top=Math.Max(bounds.Top,Math.Min(bounds.Bottom-orb.ActualHeight,point.Y+22));
            orbPlaced=true;
        } else orb.Show();
    }
    void MoveOrb(Point pointer) {
        var bounds=SystemParameters.WorkArea;
        orb.Left=Math.Max(bounds.Left,Math.Min(bounds.Right-orb.ActualWidth,pointer.X-orbGrab.X));
        orb.Top=Math.Max(bounds.Top,Math.Min(bounds.Bottom-orb.ActualHeight,pointer.Y-orbGrab.Y));
    }
    void Setup(bool test) {
        var logo=BitmapFrame.Create(Resource("logo.png"));
        win.Icon=logo;
        Find<Image>("Logo").Source=logo;
        var stack=new StackPanel { HorizontalAlignment=HorizontalAlignment.Center };
        stack.Children.Add(new Image { Source=logo, Width=38, Height=38 });
        stack.Children.Add(new Border { Background=new SolidColorBrush(Color.FromRgb(24,30,42)), CornerRadius=new CornerRadius(12), Child=badge });
        orb.Content=stack;
        orb.MouseLeftButtonDown+=(s,e)=>{
            orbDragging=true; orbMoved=false;
            var pointer=CursorDip();
            orbGrab=new Point(pointer.X-orb.Left,pointer.Y-orb.Top);
            orb.CaptureMouse();
            e.Handled=true;
        };
        orb.MouseMove+=(s,e)=>{
            if(!orbDragging) return;
            var pointer=CursorDip();
            if(Math.Abs(pointer.X-(orb.Left+orbGrab.X))>2 || Math.Abs(pointer.Y-(orb.Top+orbGrab.Y))>2) orbMoved=true;
            if(orbMoved) MoveOrb(pointer);
        };
        orb.MouseLeftButtonUp+=(s,e)=>{
            if(!orbDragging) return;
            orbDragging=false; orb.ReleaseMouseCapture(); orbPlaced=true;
            if(!orbMoved) Reveal();
            e.Handled=true;
        };
        orb.LostMouseCapture+=(s,e)=>{ orbDragging=false; if(orb.IsVisible) orbPlaced=true; };
        timer.Tick+=(s,e)=>{ if(busy) Label("Clock").Text=watch.Elapsed.ToString(@"m\:ss"); };
        Find<DockPanel>("Header").MouseLeftButtonDown+=(s,e)=>win.DragMove();
        Prompt.TextChanged+=(s,e)=>Label("Hint").Visibility=Prompt.Text.Length==0?Visibility.Visible:Visibility.Collapsed;
        Prompt.KeyDown+=(s,e)=>{if(e.Key==System.Windows.Input.Key.Enter) Run();};
        B("Send").Click+=(s,e)=>Run();
        B("Mic").Click+=(s,e)=>Dictate();
        B("Stop").Click+=(s,e)=>Stop();
        B("HidePanel").Click+=(s,e)=>win.Hide();
        B("Quit").Click+=(s,e)=>win.Close();
        B("Settings").Click+=(s,e)=>{
            var panel=Find<StackPanel>("Options");
            panel.Visibility=panel.IsVisible?Visibility.Collapsed:Visibility.Visible;
        };
        B("ConnectChatGPT").Click+=(s,e)=>Connect("codex login","ChatGPT","npm install -g @openai/codex");
        B("ConnectGemini").Click+=(s,e)=>Connect("gemini","Gemini","npm install -g @google/gemini-cli");
        var provider=Find<ComboBox>("Provider");
        foreach(var option in Providers) provider.Items.Add(option.Label);
        provider.SelectedIndex=0;
        provider.SelectionChanged+=(s,e)=>{ if(provider.SelectedIndex>=0) ModeChanged(); };
        Find<TextBox>("Model").TextChanged+=(s,e)=>Find<PasswordBox>("Secret").Clear();
        ModeChanged();
        foreach(string name in new[]{"Preview","Live","Guide"}) B(name).Click+=(s,e)=>Mode(name);
        Mode("Live");
        RefreshTargets();
        Find<ComboBox>("Target").DropDownOpened+=(s,e)=>RefreshTargets();
        if(test) return;
        tray.Icon=System.Drawing.Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);
        tray.Text="Skyfall";
        tray.MouseClick+=(s,e)=>{if(e.Button==Forms.MouseButtons.Left) Reveal();};
        tray.ContextMenuStrip=new Forms.ContextMenuStrip();
        tray.ContextMenuStrip.Items.Add("Show Skyfall",null,(s,e)=>Reveal());
        tray.ContextMenuStrip.Items.Add("Quit",null,(s,e)=>win.Close());
        tray.Visible=true;
        win.SourceInitialized+=(s,e)=>{
            var handle=new WindowInteropHelper(win).Handle;
            HwndSource.FromHwnd(handle).AddHook(OnMessage);
            if(!RegisterHotKey(handle,1,0x4002,0x20)) Label("Steps").Text="Ctrl + Space is in use. Click the microphone to dictate.";
        };
        win.Closing+=(s,e)=>{
            closing=true; Stop(); timer.Stop();
            UnregisterHotKey(new WindowInteropHelper(win).Handle,1);
            tray.Dispose(); orb.Close();
        };
        timer.Start();
    }
    IntPtr OnMessage(IntPtr hwnd,int msg,IntPtr wp,IntPtr lp,ref bool handled) {
        if(msg==0x312 && wp.ToInt32()==1) { handled=true; Dictate(); }
        return IntPtr.Zero;
    }
#if PANEL_TEST
    void Check(string file) {
        if(Local("open notepad")==null || Local("open chrome & calc")!=null || Local("Open Notepad.")==null)
            throw new Exception("Local routing failed");
        if(!IsPlan("chatgpt") || !IsPlan("gemini-plan") || !IsPlan("codex") || IsPlan("openai") ||
           !Regex.IsMatch("chatgpt:gpt-5.1",PlanSpec) || !Regex.IsMatch("gemini-plan:gemini-3-pro",PlanSpec))
            throw new Exception("Subscription routing failed");
        var provider=Find<ComboBox>("Provider");
        if(provider.Items.Count!=Providers.Length || PlannerSpec()!="openrouter:google/gemini-3.1-flash-lite" ||
           Find<StackPanel>("KeySection").Visibility!=Visibility.Visible)
            throw new Exception("Provider menu failed");
        provider.SelectedIndex=6;
        if(PlannerSpec()!="chatgpt:" || Find<StackPanel>("KeySection").Visibility!=Visibility.Collapsed)
            throw new Exception("ChatGPT plan mode failed");
        provider.SelectedIndex=7;
        if(PlannerSpec()!="gemini-plan:" || Find<StackPanel>("KeySection").Visibility!=Visibility.Collapsed)
            throw new Exception("Gemini plan mode failed");
        provider.SelectedIndex=8;
        if(PlannerSpec()!="fake:demo" || Find<StackPanel>("KeySection").Visibility!=Visibility.Collapsed)
            throw new Exception("Demo mode failed");
        provider.SelectedIndex=5;
        if(PlannerSpec()!="ollama:qwen2.5vl:7b" || Find<StackPanel>("KeySection").Visibility!=Visibility.Collapsed)
            throw new Exception("Local mode failed");
        provider.SelectedIndex=0;
        if(PlannerSpec()!="openrouter:google/gemini-3.1-flash-lite" || Find<StackPanel>("KeySection").Visibility!=Visibility.Visible)
            throw new Exception("Provider reset failed");
        Mode("Preview"); Prompt.Text="open Notepad"; Run();
        if(!Label("Steps").Text.Contains("Nothing was opened")) throw new Exception("Preview failed");
        Mode("Guide"); Prompt.Text="open Notepad"; Run();
        if(!Label("Steps").Text.Contains("Windows key")) throw new Exception("Guide failed");
        Mode("Live"); Label("TaskTitle").Text="What can I help with?";
        Label("Steps").Text="Try “open Chrome” or “open Notepad”.\nPress Ctrl + Space to dictate a request.";
        Find<StackPanel>("Options").Visibility=Visibility.Visible;
        State("Ready");
        win.Measure(new Size(438,900)); win.Arrange(new Rect(win.DesiredSize)); win.UpdateLayout();
        var visual=(FrameworkElement)win.Content;
        var bitmap=new RenderTargetBitmap(438,(int)Math.Ceiling(visual.ActualHeight),96,96,PixelFormats.Pbgra32);
        bitmap.Render(visual);
        var encoder=new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
        using(var f=File.Create(file)) encoder.Save(f);
    }
#endif
    [STAThread] static int Main(string[] args) {
        try {
            var app=new Application { ShutdownMode=ShutdownMode.OnMainWindowClose };
            var panel=new PanelApp();
#if PANEL_TEST
            System.Threading.SynchronizationContext.SetSynchronizationContext(new DispatcherSynchronizationContext()); panel.Setup(true);
            panel.Check(args[0]);
            if(args.Length>1 && args[1]=="--launch-chrome") {
                panel.Prompt.Text="open chrome";
                panel.B("Send").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                var frame=new DispatcherFrame();
                var timeout=Stopwatch.StartNew();
                var poll=new DispatcherTimer { Interval=TimeSpan.FromMilliseconds(100) };
                poll.Tick+=(s,e)=>{ if(!panel.busy || timeout.Elapsed.TotalSeconds>10) frame.Continue=false; };
                poll.Start(); Dispatcher.PushFrame(frame); poll.Stop();
                if(!panel.Label("Steps").Text.Contains("Sent the launch") ||
                   Process.GetProcessesByName("chrome").Length==0)
                    throw new Exception(panel.Label("Steps").Text);
            }
            return 0;
#else
            panel.Setup(false);
            app.MainWindow=panel.win;
            panel.win.Loaded+=(s,e)=>panel.Prompt.Focus();
            return app.Run(panel.win);
#endif
        } catch(Exception e) {
#if PANEL_TEST
            File.WriteAllText(args[0]+".log",e.ToString());
#else
            MessageBox.Show(e.GetBaseException().Message,"Skyfall");
#endif
            return 1;
        }
    }
}
