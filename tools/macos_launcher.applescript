on run
    set supportDir to (POSIX path of (path to library folder from user domain)) & "Application Support/Driving Test Local Demo"
    set configPath to supportDir & "/project-path"
    set projectPath to ""
    try
        set projectPath to do shell script "/bin/cat " & quoted form of configPath
    end try
    if not my validProject(projectPath) then
        set projectPath to (POSIX path of (path to documents folder from user domain)) & "ChatGPT/UK Driving Test Bot/excel-driving-test-automation"
    end if
    if not my validProject(projectPath) then
        try
            set projectPath to POSIX path of (choose folder with prompt "Select the excel-driving-test-automation project folder")
        on error number -128
            return
        end try
    end if
    if not my validProject(projectPath) then
        display alert "Cannot start launcher" message "The selected folder must contain demo_launcher.py and its own configured .venv environment." as critical
        return
    end if
    try
        do shell script "/bin/mkdir -p " & quoted form of supportDir & " && /usr/bin/printf '%s\\n' " & quoted form of projectPath & " > " & quoted form of configPath
        set pythonPath to projectPath & "/.venv/bin/python"
        set launcherPath to projectPath & "/demo_launcher.py"
        do shell script "cd " & quoted form of projectPath & " && " & quoted form of pythonPath & " -u " & quoted form of launcherPath & " 2>&1"
    on error errorText number errorNumber
        if (length of errorText) > 2000 then set errorText to text 1 thru 2000 of errorText
        display alert "Launcher could not start" message ("Error " & errorNumber & ": " & errorText) as critical
    end try
end run

on validProject(projectPath)
    if projectPath is "" then return false
    try
        do shell script "/bin/test -f " & quoted form of (projectPath & "/demo_launcher.py") & " && /bin/test -x " & quoted form of (projectPath & "/.venv/bin/python")
        return true
    on error
        return false
    end try
end validProject
