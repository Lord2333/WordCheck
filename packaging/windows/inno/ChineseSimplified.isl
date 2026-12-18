; WordCheck Inno Setup 6 Simplified Chinese localization overlay
; Stacked onto compiler:Default.isl so all Inno Setup 6.x keys always have a valid fallback.

[LangOptions]
LanguageName=简体中文
LanguageID=$0804
LanguageCodePage=936
DialogFontName=Microsoft YaHei UI
DialogFontSize=9
WelcomeFontName=Microsoft YaHei UI
WelcomeFontSize=12
TitleFontName=Microsoft YaHei UI
TitleFontSize=24
CopyrightFontName=Microsoft YaHei UI
CopyrightFontSize=9

[Messages]
SetupAppTitle=安装程序
SetupWindowTitle=安装 - %1
UninstallAppTitle=卸载
UninstallAppFullTitle=%1 卸载程序

; *** Common buttons
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=安装(&I)
ButtonOK=确定
ButtonCancel=取消
ButtonYes=是(&Y)
ButtonYesToAll=全是(&A)
ButtonNo=否(&N)
ButtonNoToAll=全否(&O)
ButtonFinish=完成(&F)
ButtonBrowse=浏览(&R)...
ButtonWizardBrowse=浏览(&R)...
ButtonNewFolder=新建文件夹(&M)

; *** General wizard messages
ClickNext=单击“下一步”继续，或单击“取消”退出安装程序。
BeveledLabel=WordCheck 技术报告检验工作台
ExitSetupTitle=退出安装程序
ExitSetupMessage=安装尚未完成。如果现在退出，将不会安装此程序。%n%n您可以稍后再次运行安装程序以完成安装。%n%n确定要退出安装程序吗？
SetupAppRunningError=安装程序检测到 %1 正在运行。%n%n请先在屏幕右下角系统托盘中退出 %1，然后单击“确定”继续，或单击“取消”退出安装。
UninstallAppRunningError=卸载程序检测到 %1 正在运行。%n%n请先在屏幕右下角系统托盘中退出 %1，然后单击“确定”继续，或单击“取消”退出卸载。

; *** Welcome page
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=本向导将在您的计算机上安装 [name/ver]。%n%nWordCheck 安装完成后将以系统托盘方式在本地运行，并自动打开浏览器进入工作台。%n%n建议您在继续之前关闭正在运行的旧版程序。

; *** License page
WizardLicense=许可协议
LicenseLabel=请在继续之前阅读以下开源许可协议。
LicenseLabel3=请仔细阅读以下许可协议。您必须接受此协议中的条款，才能继续安装。
LicenseAccepted=我同意此协议(&A)
LicenseNotAccepted=我不同意此协议(&D)

; *** Select Destination Location page
WizardSelectDir=选择目标位置
SelectDirDesc=您想将 [name] 安装在什么位置？
SelectDirLabel3=安装程序将把 [name] 安装到以下文件夹。
SelectDirBrowseLabel=若要继续，请单击“下一步”。如果您想选择其他文件夹，请单击“浏览”。
DiskSpaceGBLabel=至少需要 [gb] GB 的可用磁盘空间。
DiskSpaceMBLabel=至少需要 [mb] MB 的可用磁盘空间。

; *** Select Additional Tasks page
WizardSelectTasks=选择附加任务
SelectTasksDesc=要执行哪些附加任务？
SelectTasksLabel2=请选择在安装 [name] 期间希望执行的附加任务，然后单击“下一步”。

; *** Ready to Install page
WizardReady=准备安装
ReadyLabel1=安装程序现已准备好在您的计算机上开始安装 [name]。
ReadyLabel2a=单击“安装”继续，或如果您想查看或更改任何设置，请单击“上一步”。
ReadyMemoDir=目标位置：
ReadyMemoTasks=附加任务：

; *** Installing page
WizardInstalling=正在安装
InstallingLabel=安装程序正在您的计算机上安装 [name]，请稍候...
StatusExtractFiles=正在解压程序文件...
StatusCreateIcons=正在创建快捷方式...
StatusRollback=正在回滚更改...

; *** Finished page
FinishedHeadingLabel=[name] 安装完成
FinishedLabelNoIcons=安装程序已在您的计算机上完成了 [name] 的安装。
FinishedLabel=安装程序已在您的计算机上完成了 [name] 的安装。您可以通过桌面或开始菜单快捷方式启动，程序将在后台托盘运行并自动打开浏览器。
ClickFinish=单击“完成”退出安装程序。

; *** Uninstall messages
ConfirmUninstall=您确定要卸载 %1 及其程序文件吗？%n%n提示：您的本地审校记录、词库与配置文件默认保留在用户数据目录（%%LOCALAPPDATA%%\WordCheck\data）中，不会被自动删除。
UninstallStatusLabel=正在从您的计算机中移除 %1，请稍候...
UninstalledAll=%1 已成功从您的计算机中卸载。
UninstalledMost=%1 卸载完成。%n%n部分文件无法自动移除，如有需要可手动删除。
