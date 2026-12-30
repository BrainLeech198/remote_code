import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ApplicationWindow {
    id: root
    visible: true
    width: 1280; height: 720
    minimumWidth: 1040; minimumHeight: 640
    title: "Remote Code"
    color: "#f4f6fa"
    property int page: initialPage===-2 ? 0 : initialPage
    property string localAddress: ""
    property string summary: ""
    property string hint: ""
    property bool sharing: false
    property var nearby: []
    Connections {
        target: home
        function onState(ip,label,activeShare,rows) { localAddress=ip; summary=label; sharing=activeShare; nearby=rows }
        function onMessage(msg) { hint=msg }
    }
    property bool demo: initialPage >= 0
    property color ink: "#13203b"
    property color blue: "#295bed"
    property string note: "正在获取授权画面…"
    property bool control: false
    property bool legacy: false
    property bool canInput: false
    property point remotePoint: Qt.point(-1,-1)
    property string aiStatus: ""
    property string qualityName: "均衡"
    Dialog {
        id: aiDialog
        anchors.centerIn: parent
        modal: true
        title: "接入 Codex"
        standardButtons: Dialog.Ok | Dialog.Cancel
        contentItem: T {
            text: "允许 Codex 使用 " + targetName + " 的本次授权？\n这将更新本机 MCP 配置，其他已接入的有效会话仍可访问。"
        }
        onAccepted: { aiStatus="正在配置…"; live.enroll() }
    }
    onActiveChanged: if (!active && control && !legacy) live.eventPacket(0,0,0,0)
    onControlChanged: {
        if (control) screen.forceActiveFocus()
        else if (!legacy) live.eventPacket(0,0,0,0)
    }
    Connections {
        target: live
        function onShown(url, status) { shot=url; note=status }
        function onCursor(x,y) { remotePoint=Qt.point(x,y) }
        function onInputReady(ok) { canInput=ok; control=ok && active }
        function onCodexResult(message) { aiStatus=message }
        function onModeResult(mode) {
            qualityName=({"smooth":"流畅","balanced":"均衡","text":"文字清晰"})[mode] || "切换失败"
        }
    }
    property string shot: ""
    component T: Text {
        font.family: "Microsoft YaHei UI"
        font.pixelSize: 15
        color: root.ink
        textFormat: Text.PlainText
    }
    component Btn: Button {
        id: btn
        property bool primary: false
        implicitHeight: 44
        implicitWidth: Math.max(96,contentItem.implicitWidth+36)
        background: Rectangle {
            radius: 10
            color: btn.primary ? (btn.hovered ? "#1946cd" : root.blue) : (btn.hovered ? "#edf2ff" : "white")
            border.color: btn.primary ? root.blue : "#dce3ef"
        }
        contentItem: T { text: btn.text; color: btn.primary ? "white" : root.ink; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
    }
    component Card: Rectangle { radius: 18; color: "white"; border.color: "#e5eaf3" }
    component Logo: Rectangle {
        width: 36; height: 36; radius: 11; color: "#101e42"
        Rectangle { x: 6; y: 6; width: 24; height: 24; radius: 12; color: "#ffda45" }
        Rectangle { x: 11; y: 4; width: 21; height: 21; radius: 11; color: "#305eff" }
    }
    component Monitor: Rectangle {
        width: 48; height: 48; color: "#eef3ff"; radius: 13
        Rectangle { x: 12; y: 13; width: 24; height: 17; radius: 3; color: "transparent"; border.width: 2; border.color: root.blue }
        Rectangle { x: 18; y: 33; width: 12; height: 2; color: root.blue }
    }
    RowLayout {
        anchors.fill: parent; spacing: 0; visible: page===0
        Rectangle {
            Layout.fillHeight: true; Layout.preferredWidth: 210; color: "white"
            Row { x: 23; y: 31; spacing: 9; Logo {}
                T { text: "Remote Code"; font.bold: true; font.pixelSize: 19; topPadding: 5 }
            }
            Column {
                x: 15; y: 120; spacing: 9
                Repeater {
                    model: demo ? ["首页","我的设备","AI 协助","连接记录"] : ["首页","选择网卡","高级工具","连接记录"]
                    Rectangle {
                        MouseArea { anchors.fill: parent; enabled: !demo; onClicked: { if(index===1) home.network(); else if(index===2) home.classic(); else if(index===3) home.sessionsDialog(); else hint="" } }
                        width: 180; height: 49; radius: 10; color: index===0 ? "#edf2ff":"white"
                        T { x: 18; anchors.verticalCenter: parent.verticalCenter; font.family: "Segoe MDL2 Assets"; font.pixelSize: 19; text: ["\ue80f","\ue7f4","\ue945","\ue81c"][index]; color: index===0 ? blue:"#62718c" }
                        T { x: 57; anchors.verticalCenter: parent.verticalCenter; text: modelData; font.bold: index===0; color: index===0 ? blue:"#53617a" }
                    }
                }
            }
            Btn { x: 24; y: parent.height-74; visible: !demo; text:"检查更新"; onClicked: home.updateCheck() }
        }
        ColumnLayout {
            Layout.fillWidth: true; Layout.fillHeight: true; Layout.margins: 44; spacing: 20
            RowLayout {
                T { text: "远程连接"; font.bold: true; font.pixelSize: 29; Layout.fillWidth: true }
                T { text: hint; Layout.maximumWidth: 420; elide: Text.ElideRight; color: blue }
                T { text: demo ? "●   局域网可用" : summary; Layout.maximumWidth: 240; elide: Text.ElideRight; color: "#078464"; font.pixelSize: 14 }
            }
            RowLayout {
                spacing: 20
                Card {
                    Layout.fillWidth: true; Layout.preferredWidth: 5; Layout.preferredHeight: 216
                    Column {
                        x: 26; y: 24; width: parent.width-52; spacing: 16
                        T { text: "控制其他设备"; font.bold: true; font.pixelSize: 20 }
                        Rectangle {
                            width: parent.width; height: 50; radius: 10; border.color: "#ccd5e7"
                            TextField { id: address; anchors.fill: parent; placeholderText: "输入远程设备地址 IP:端口"; background: Item {} onAccepted: if(!demo) home.connectTo(text) }
                        }
                        Btn { text: "立即连接     →"; width: parent.width; primary: true; onClicked: { if(demo) page=1; else home.connectTo(address.text) } }
                    }
                }
                Rectangle {
                    Layout.fillWidth: true; Layout.preferredWidth: 5; Layout.preferredHeight: 216; radius: 18; clip: true
                    gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position: 0; color: "#122859" } GradientStop { position: 1; color: "#264ed0" } }
                    Repeater {
                        model: 5
                        Rectangle { width: 110+index*48; height: width; radius: width/2; x: parent.width-74-width/2; y: 108-height/2; color: "transparent"; border.color: "#456df0" }
                    }
                    Rectangle { x: parent.width-109; y: 72; width: 72; height: 72; radius: 36; color: "#ffdb50"
                        Rectangle { x: 12; y: -5; width: 65; height: 65; radius: 33; color: "#1536a0" }
                    }
                    Column { x: 26; y: 24; spacing: 14
                        T { text: "允许他人协助"; color: "white"; font.bold: true; font.pixelSize: 20 }
                        T { text: demo ? "192.168.31.246":localAddress; color: "white"; font.family: "Segoe UI"; font.weight: Font.DemiBold; font.pixelSize: demo ? 32:22 }
                        Row { spacing: 6
                            Btn { text: sharing ? "停止共享":"开启共享"; onClicked: { if(demo) page=2; else home.share() } }
                            Btn { text: summary==="已暂停" ? "恢复" : summary.indexOf("授权中")===0 ? "暂停":"指纹 / 暂停"; visible:sharing; onClicked: home.details() }
                        }
                    }
                }
            }
            T { text: demo ? "附近设备    3" : "附近设备    "+nearby.length; font.pixelSize: 19; font.bold: true; Layout.topMargin: 8 }
            Card {
                Layout.fillWidth: true; Layout.fillHeight: true
                T { anchors.centerIn: parent; visible: !demo && !nearby.length; text: "等待附近设备开启共享，也可手动输入地址"; color:"#75849d" }
                Flickable {
                    anchors.fill: parent; clip:true; contentHeight: Math.max(height, nearby.length*82)
                    Column { width:parent.width; height:parent.contentHeight
                    Repeater {
                        model: demo ? ["机器人一体机","办公室电脑","测试工作站"] : nearby
                        Item {
                            width: parent.width; height: demo ? parent.height/3:82
                            Rectangle { visible: index>0; width: parent.width-50; x: 25; height: 1; color: "#edf0f6" }
                            RowLayout {
                                anchors.fill: parent; anchors.leftMargin: 24; anchors.rightMargin: 24; spacing: 16
                                Monitor {}
                                Column { Layout.fillWidth: true; spacing: 4
                                    T { text: demo ? modelData:modelData.name; width:280; elide:Text.ElideRight; font.bold: true; font.pixelSize: 16 }
                                    T { text: demo ? "Windows   ·   192.168.31."+[99,52,108][index] : modelData.address; color: "#75849d"; font.pixelSize: 13 }
                                }
                                T { text: "●  在线"; color: "#078464"; Layout.rightMargin: 48 }
                                Btn { text: "连接"; implicitHeight: 38; onClicked: { if(demo) page=1; else home.connectTo(modelData.address) } }
                            }
                        }
                        }
                    }
                }
            }
        }
    }
    Rectangle {
        anchors.fill: parent; visible: page===2; color: "#e6ecf8"
        Card {
            anchors.centerIn: parent; width: 510; height: 590
            Column {
                x: 34; y: 30; spacing: 15
                Logo {}
                T { text: "允许 Luke 的电脑连接？"; font.bold: true; font.pixelSize: 24 }
                T { text: "192.168.31.246     ·     核对码   628 394"; color: "#61708c" }
                Repeater {
                    model: ["仅观看","远程控制","AI 诊断","完全控制"]
                    Rectangle { width: 442; height: 57; radius: 11; border.color: index===3 ? blue:"#e3e8f0"; color: index===3 ? "#eef3ff":"white"
                        T { x: 16; y: 17; text: (index===3 ? "●    ":"○    ")+modelData; font.bold: true; color: index===3 ? blue:ink }
                        T { x: 165; y: 18; font.pixelSize: 13; color: "#566886"; text: ["查看本机屏幕","操作鼠标和键盘","只读检查指定项目","AI 全权托管  ·  仅本次连接"][index] }
                    }
                }
                T { text: "对方和 AI 可执行命令，读写当前账号可访问的文件。"; color: "#9b560c"; font.pixelSize: 14 }
                Row { spacing: 12; Btn { text: "拒绝"; width: 140; onClicked: page=0 } Btn { text: "同意并授权"; width: 290; primary: true; onClicked: page=1 } }
            }
        }
    }
    Rectangle {
        anchors.fill: parent; visible: page===1 || initialPage===-1; color: "#101625"
        RowLayout {
            x: 20; y: 13; width: parent.width-40; spacing: 14
            Logo {}
            T { text: demo ? "机器人一体机" : targetName; font.bold: true; color: "white"; font.pixelSize: 17 }
            T { text: demo ? "●  局域网直连" : legacy ? "兼容预览" : "实时桌面"; color: "#76e6c1"; Layout.fillWidth: true }
            Repeater { model: demo ? ["显示器  1","画质  高清","文件","终端","AI 协助"] : []
                T { text: modelData; color: "#dae3ff"; Layout.rightMargin: 15 }
            }
            Btn {
                visible: !demo && !legacy
                enabled: shot!=="" && qualityName!=="切换中"
                text: qualityName + "  ▾"
                onClicked: modes.open()
                Menu {
                    id: modes
                    y: parent.height
                    MenuItem { text: "流畅 · 1280"; onTriggered: { qualityName="切换中"; live.quality("smooth") } }
                    MenuItem { text: "均衡 · 1920"; onTriggered: { qualityName="切换中"; live.quality("balanced") } }
                    MenuItem { text: "文字清晰 · 原始尺寸"; onTriggered: { qualityName="切换中"; live.quality("text") } }
                }
            }
            Btn { visible: !demo; enabled: legacy || canInput; text: control ? "停止输入": legacy ? "允许点击与滚动" : canInput ? "开启键鼠":"仅观看"; primary: control; onClicked: control=!control }
            Btn { visible: !demo && !legacy; text: "接入 Codex"; enabled: shot!=="" && aiStatus!=="正在配置…"; onClicked: { control=false; aiDialog.open() } }
            Btn { text: root.visibility===Window.FullScreen ? "退出全屏":"全屏"; onClicked: root.visibility===Window.FullScreen ? root.showNormal() : root.showFullScreen() }
            Btn { text: "关闭窗口"; onClicked: { if(demo) page=0; else root.close() } }
        }
        Rectangle {
            x: 16; y: 70; width: parent.width-32; height: parent.height-114; color: "#080e1d"; radius: 10
            Image {
                id: screen
                objectName: "desktopSurface"
                onActiveFocusChanged: if (!activeFocus && control && !legacy) live.eventPacket(0,0,0,0)
                anchors.fill: parent; source: shot; cache: false; fillMode: Image.PreserveAspectFit
                Rectangle {
                    visible: !demo && !legacy && shot!=="" && remotePoint.x>=0
                    x: (screen.width-screen.paintedWidth)/2+remotePoint.x*screen.paintedWidth-5
                    y: (screen.height-screen.paintedHeight)/2+remotePoint.y*screen.paintedHeight-5
                    width: 11; height: 11; radius: 6; color: "#295bed"; border.width: 2; border.color: "white"
                }
                MouseArea {
                    enabled: control && !demo && shot!==""
                    anchors.centerIn: parent; width: screen.paintedWidth; height: screen.paintedHeight
                    hoverEnabled: !legacy
                    acceptedButtons: legacy ? Qt.LeftButton : Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                    onPositionChanged: m => { if (!legacy) live.eventPacket(3,0,m.x/width,m.y/height) }
                    onPressed: m => { screen.forceActiveFocus(); if (!legacy) live.eventPacket(4,m.button,m.x/width,m.y/height) }
                    onReleased: m => { if (!legacy) live.eventPacket(5,m.button,m.x/width,m.y/height) }
                    onCanceled: if (!legacy) live.eventPacket(0,0,0,0)
                    onClicked: m => { if (legacy) backend.pointer(m.x/width,m.y/height,0) }
                    onWheel: w => {
                        if (legacy) backend.pointer(w.x/width,w.y/height,w.angleDelta.y)
                        else live.eventPacket(6,w.angleDelta.y,w.x/width,w.y/height)
                    }
                }
            }
            Rectangle {
                anchors.fill: parent; visible: demo; radius: 10
                gradient: Gradient { GradientStop { position: 0; color: "#102b65" } GradientStop { position: 1; color: "#4784ef" } }
                Rectangle {
                    anchors.centerIn: parent; width: parent.width*0.72; height: parent.height*0.78; color: "#101728"; radius: 12
                    T { x: 25; y: 17; text: "●   ●   ●         PowerShell     /     D:\\robot"; color: "#bdcce9" }
                    Rectangle { y: 53; height: 1; width: parent.width; color: "#2c364b" }
                    Column { x: 32; y: 85; spacing: 18
                        Repeater { model: ["PS D:\\robot>  python diagnose.py","Scanning project files…","  [OK]   Configuration loaded","  [OK]   Application online","  [OK]   40 log files found","PS D:\\robot>  ▌"]
                            T { text: modelData; font.family: "Consolas"; font.pixelSize: 18; color: index>1 && index<5 ? "#64e2bc":"#dae5ff" }
                        }
                    }
                }
            }
        }
        T { x: 24; y: parent.height-33; color: "#b0c1df"; text: demo ? "完全控制      ·      Codex 已接入" : note }
        T { anchors.right: parent.right; anchors.rightMargin: 24; y: parent.height-33; color: "#b0c1df"; text: demo ? "1080p     60 FPS      18 ms       ↓ 8.4 Mbps" : aiStatus || "关闭窗口不会断开会话" }
    }
    T { visible: demo; anchors.bottom: parent.bottom; anchors.bottomMargin: 10; anchors.horizontalCenter: parent.horizontalCenter; text: "设计预览  /  模拟数据"; color: "#8191ad"; font.pixelSize: 12 }
    Connections {
        target: backend
        function onFrame(url, status) { shot=url; note=status; if (!url) control=false }
    }
}
