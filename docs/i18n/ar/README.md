<div dir="rtl">

<div align="center">

<a href="https://aipager.run"><img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/logo.png" width="96" height="96" alt="aipager"></a>

# aipager

<!-- i18n-source: README.md @ b664aeaf -->

<h3>أصبح Claude مجرد دردشة أخرى.</h3>

جلسات [Claude Code](https://claude.com/claude-code) الخاصة بك في Telegram، بجانب عائلتك وأصدقائك وفريقك.<br>
تعمل على كمبيوترك أنت. أينما كنت، يمكنك متابعتها والإجابة عن أسئلتها وإعطاؤها المهمة التالية.

<p>
<a href="https://pypi.org/project/aipager/"><img alt="PyPI" src="https://img.shields.io/pypi/v/aipager?style=flat-square&label=pypi&labelColor=181c20&color=2aabee"></a>
<a href="https://pypi.org/project/aipager/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/aipager?style=flat-square&labelColor=181c20&color=2aabee"></a>
<a href="https://github.com/dev-aly3n/aipager/actions/workflows/test.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/dev-aly3n/aipager/test.yml?branch=main&style=flat-square&label=tests&labelColor=181c20"></a>
<img alt="Linux and macOS" src="https://img.shields.io/badge/runs%20on-Linux%20%7C%20macOS-2aabee?style=flat-square&labelColor=181c20">
<a href="../../../LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2aabee?style=flat-square&labelColor=181c20"></a>
</p>

**[الموقع](https://aipager.run)** · **[التثبيت](#install)** · **[التوثيق](https://aipager.run/ar/docs)** · **[الأمان](https://aipager.run/ar/docs/security)** · **[سجل التغييرات](../../../CHANGELOG.md)**

**اقرأ بلغة أخرى:** [English](../../../README.md) ·&rlm; [Español](../es/README.md) ·&rlm; [Русский](../ru/README.md) ·&rlm; [Português (Brasil)](../pt-BR/README.md) ·&rlm; [简体中文](../zh-Hans/README.md) ·&rlm; [Français](../fr/README.md) ·&rlm; [Deutsch](../de/README.md) ·&rlm; [한국어](../ko/README.md) ·&rlm; [Bahasa Indonesia](../id/README.md) ·&rlm; [Українська](../uk/README.md) ·&rlm; [Italiano](../it/README.md) ·&rlm; [Türkçe](../tr/README.md) · [فارسی](../fa/README.md) · [Tiếng Việt](../vi/README.md)

<sub>هذه الصفحة مترجمة عن الإنجليزية؛ إذا اختلفت النسختان، فالنسخة الإنجليزية هي الصحيحة. ([English](../../../README.md))</sub>

<br>

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/hero.webp" width="100%" alt="رسالة مكتوبة في Telegram تصل إلى Claude Code في الطرفية، وبطاقة في الدردشة تحدّث نفسها بينما يعمل Claude">

<sub>ما يُكتب في Telegram يكتبه aipager في Claude Code على كمبيوترك، وتحدّث بطاقة واحدة نفسها طوال المهمة.</sub>

</div>

<br>

## <a id="why-aipager"></a>لماذا aipager

<table>
<tr>
<td width="33%" valign="top">

**📟 بطاقة حيّة لكل مهمة**<br>
ما يفعله Claude الآن: الأدوات التي يشغّلها، والسياق، والتكلفة، والأسطر المتغيرة، ثم الإجابة. البطاقة تحدّث نفسها، فتبقى الدردشة هادئة.

</td>
<td width="33%" valign="top">

**⚡ التحدث معه وهو يعمل**<br>
تُكتب رسالتك في الجلسة فورًا، حتى أثناء عمل Claude، تمامًا كما لو كتبتها في الطرفية. 👀 تعني أنها أُرسلت، و👍 تعني أن Claude أخذها.

</td>
<td width="33%" valign="top">

**✅ الإجابة بضغطة واحدة**<br>
تصل طلبات الإذن وأسئلة Claude مع زر لكل إجابة. والزر المتبقي من مهمة انتهت يرفض بدل أن يؤثر في المهمة التالية.

</td>
</tr>
<tr>
<td width="33%" valign="top">

**🛡️ ثلاثة أوضاع للأذونات**<br>
💬 وضع «اسأل»، و🤖 الوضع التلقائي (الافتراضي للجلسات الجديدة)، و🔓 وضع الوصول الكامل، لكل جلسة على حدة، ويمكن تغييره متى شئت عبر &lrm;`/mode`.

</td>
<td width="33%" valign="top">

**👥 مصمَّم للفرق**<br>
يكفي إضافة البوت إلى مجموعة. كل رسالة تعمل بدور مرسلها، ويمكن حصر الأعضاء في مجلداتهم، وكل ضغطة تُسجَّل في سجل التدقيق.

</td>
<td width="33%" valign="top">

**🔒 لا وسيط بينك وبينه**<br>
لا خادم لـ aipager، ولا حساب، ولا منفذ مفتوح. توكن البوت الخاص بك، وكمبيوترك، ودردشاتك.

</td>
</tr>
</table>

## &rlm;<a id="aipager-vs-claude-code-remote-control"></a>aipager مقابل Claude Code Remote Control

| | Claude Code Remote Control | aipager |
|---|---|---|
| عدد الأشخاص في جلسة واحدة | حساب واحد؛ والآخرون يقرؤون رابطًا فقط | مجموعة، لكل شخص دوره |
| موافقة شخص آخر | غير متاحة | أي شخص يسمح دوره بذلك، باسمه في الدردشة |
| مفتاح API أو بوابة | لا يقبله | مُختبَر |
| Bedrock أو Vertex أو Foundry | لا يقبله | مُختبَر، دون تسجيل الدخول السحابي |
| أين تُحفظ المحادثة | خوادم Anthropic | دردشات Telegram الخاصة بك |
| إغلاق الطرفية | يصبح غير متصل | يبقى يعمل |
| الوصول الكامل من الهاتف | لا يمكن اختياره | &lrm;`/mode` |
| الإعداد | أمر واحد | أربعة أوامر وبوت خاص بك |

**متى يكفي Remote Control؟** إن كان العمل فرديًا، وتسجيل الدخول بخطة claude.ai، والمطلوب تطبيق Anthropic نفسه، فـ Remote Control مدمج ويبدأ بأمر واحد. يمكنك استخدامه. ويوم يظهر شخص ثانٍ، أو مفتاح API، أو بوابة، أو مزوّد سحابي، يبدأ دور aipager.

**[المقارنة الكاملة ←](https://aipager.run/ar/vs/claude-code-remote-control)**<br>
<sub>رُوجعت الصفحة في ٩ ديسمبر ٢٠٢٦، على توثيق Remote Control من Anthropic وعلى aipager 1.8.2.</sub>

## <a id="a-quick-tour"></a>جولة سريعة

### <a id="questions-come-to-you"></a>الأسئلة تأتي إليك

عندما يسألك Claude عن شيء أو يحتاج إلى إذن، يصل السؤال إلى دردشتك مع زر لكل إجابة، ويخبرك الشريط المثبّت بما ينتظرك. وتُكتب ضغطتك في الجلسة كما لو جاءت من لوحة المفاتيح، وتعرض الطرفية الإجابة نفسها.

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/question.webp" width="100%" alt="يسأل Claude هل يرفع مهلة الانتظار أم ينتظر ملف تعريف الارتباط؛ والإجابة التي ضُغطت في Telegram تُختار في الطرفية">

### <a id="three-permission-modes"></a>ثلاثة أوضاع للأذونات

كل جلسة في واحد من ثلاثة أوضاع، ويمكن تغييره متى شئت عبر &lrm;`/mode`، حتى أثناء عمل Claude.

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/modes.webp" width="100%" alt="المهمة نفسها في وضع «اسأل» والوضع التلقائي ووضع الوصول الكامل">

| الوضع | ما الذي يحدث |
|---|---|
| 💬 **وضع «اسأل»**<br>&lrm;`/mode ask` | يسأل Claude قبل كل إجراء. |
| 🤖 **الوضع التلقائي**، الافتراضي<br>&lrm;`/mode auto` | فحص الأمان في Claude Code نفسه يشغّل الإجراءات الآمنة ويوقف الخطرة ليعود القرار إليك. |
| 🔓 **وضع الوصول الكامل**<br>&lrm;`/mode full` | كل شيء يعمل دون أي فحص. للمشرفين، ولك أنت في دردشتك الخاصة مع البوت. |

التبديل بين وضع «اسأل» والوضع التلقائي يحدث في مكانه، دون إعادة تشغيل. الدخول إلى وضع الوصول الكامل أو الخروج منه يعيد تشغيل الجلسة ويحتفظ بالمحادثة. وتصلك أسئلة Claude في كل الأوضاع.

### <a id="your-team-in-one-group"></a>فريقك في مجموعة واحدة

يمكنك إضافة البوت إلى مجموعة ومنح كل عضو دورًا: `owner` أو `admin` أو `user` أو `read_only`. في المجموعة لا يستجيب البوت إلا للأوامر والردود على رسائله والإشارات إليه (&lrm;`@aipagerbot fix the tests`،&rlm; &lrm;`/web run the tests`)، وكل رسالة تعمل بدور مرسلها: الأداة التي لا يحق للدور استخدامها تُرفض قبل أن تعمل. العضو ذو الدور `user` أو `read_only` لا يعمل إلا داخل مجلده الجذر (افتراضيًا &lrm;`~/aipager-users/<label>`&lrm;). ويمكن لأشخاص آخرين أيضًا أن تكون لهم دردشتهم الخاصة مع البوت.

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/team.webp" width="100%" alt="مجموعة فريق يُرفض فيها أمر بسبب دور أحد الأعضاء بينما تنجح الاختبارات">

> **⚠️ مهم:** إضافة عضو تمنحه حق تشغيل الشيفرة على كمبيوترك. يُرجى قراءة [نموذج الثقة](groups.md) قبل مشاركة البوت.

للإعداد: إضافة البوت إلى المجموعة مشرفًا (ليتمكن من تثبيت شريط حالة المجموعة)، ثم تشغيل `aipager config` مرة أخرى واختيار **Add a group scope**. يضيف المعالج كل عضو بدور، ويسأل عن المجلد الجذر للأعضاء، ويعيد تحميل إعدادات aipager العامل.

### <a id="a-dashboard-inside-telegram"></a>لوحة تحكم داخل Telegram

الأمر &lrm;`/app` يفتح Mini App: جلساتك مع إيقاف وإنهاء وإعادة التشغيل وإعادة التسمية وتبديل الوضع، وعارض diff لكل `Write` و`Edit`، والإعدادات، وللمالك «الإبلاغ عن مشكلة». يقدّمه aipager نفسه، وهو مفعّل افتراضيًا، ويُتحقق من كل طلب بتوقيع Telegram. وإن كنت في أكثر من دردشة، فصفّ أسماء الدردشات في الأعلى ينقلك بينها. لإيقافه: `aipager miniapp disable`، ويمكن أيضًا توجيهه إلى عنوانك الخاص ([الطريقة](security.md#mini-app-tunnel)).

### <a id="fifteen-languages"></a>خمس عشرة لغة

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/languages.webp" width="420" align="left" alt="طلب إذن بالفارسية، من اليمين إلى اليسار، بأرقام فارسية">

- يتحدث English وEspañol وРусский وPortuguês (Brasil) و简体中文 وFrançais وDeutsch و한국어 والعربية وBahasa Indonesia وУкраїнська وItaliano وTürkçe وفارسی وTiếng Việt.
- يمكنك اختيار لغة عبر &lrm;`/language`، أو ترك الدردشة الخاصة تتبع لغة تطبيق Telegram لديك.
- الفارسية والعربية تُقرآن من اليمين إلى اليسار، بأرقامهما الخاصة.
- لا يتغير إلا نص aipager نفسه. أما جلساتك فلا: يجيب Claude بلغة رسالتك.
- هذه الصفحة و[التوثيق](#documentation) مترجمان أيضًا.

<br clear="left">

### <a id="and-the-small-things"></a>والتفاصيل الصغيرة

- **جلسات كثيرة، وبوت واحد.** الرسالة العادية تذهب إلى الجلسة التي تحدثت معها آخر مرة؛ وللتحدث مع جلسة أخرى: الرد على إحدى رسائلها، أو إرسال &lrm;`/x1 <message>`&lrm;.
- **لا شيء يختلط.** الرسالة المرسلة بينما طلب إذن أو سؤال مفتوح تنتظر حتى تأتي إجابتك، فلا تُقرأ أبدًا على أنها الإجابة.
- **صور وملفات ورسائل صوتية.** تُحوَّل الرسائل الصوتية إلى نص على كمبيوترك، مع الإضافة الاختيارية `voice`.
- **يُعلمك.** حين يقترب السياق من الامتلاء، وحين تُلخَّص المحادثة، وحين تنتهي جلسة، وحين تصمت جلسة طويلًا.
- **الجلسات تصمد أمام كل شيء.** يعمل Claude داخل `dtach`، فيواصل عمله بعد إغلاق الطرفية أو انقطاع SSH أو إعادة تشغيل aipager.

## <a id="how-it-works"></a>كيف يعمل

<img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/how-it-works.webp" width="100%" alt="Claude Code وهوكه وaipager وTelegram ودردشاتك، في صف واحد">

يعمل Claude Code في طرفية حقيقية داخل `dtach`، فلا يحتاج أحد إلى إبقاء نافذة مفتوحة. كل خطوة تطلق [هوك](hooks.md) يرسل حزمة بيانات واحدة إلى aipager عبر مقبس محلي، فيعدّل aipager رسالة في دردشتك. وتعود إجاباتك بالطريق نفسه: قرار للهوك الذي يحتجز الاستدعاء، أو ضغطات مفاتيح في الجلسة. تبقى الطرفية مصدر الحقيقة. المزيد في [البنية](architecture.md).

## <a id="install"></a>التثبيت

على Linux أو macOS، بأي معمارية. يلزمك Claude Code مسجَّل الدخول على هذا الكمبيوتر، وبوت Telegram: يمكنك إنشاء واحد عبر &lrm;[@BotFather](https://t.me/BotFather) ثم الضغط على Start فيه.

<div dir="ltr">

```sh
curl -fsSL https://aipager.run/install | sh   # uv أو pipx أو Homebrew: أيّها لديك
aipager config                                # توكن البوت، ودردشتك، وهوكات Claude Code
aipager service install                       # يُبقي aipager يعمل بعد تسجيل خروجك
aipager session api                           # Claude Code في هذا المجلد، وفي دردشتك
```

</div>

يستخدم المثبّت `uv` إن كان لديك، وإلا `pipx`، وإلا (على macOS) Homebrew، ويثبّت `uv` إن لم يجد أيًّا منها. يأتي `dtach` مع aipager (الحزمة [`dtach-bin`](https://pypi.org/project/dtach-bin/))، فلا شيء آخر لتثبيته. والأمر `aipager config` معالج إعداد: يتحقق من توكن البوت ومن دردشتك، ثم يضيف هوكات aipager إلى &lrm;`~/.claude/settings.json` بدلًا منك. لا حاجة إلى تعديل أي ملف يدويًا.

<details>
<summary><b>التثبيت بواسطة وكيل برمجة</b></summary>

<br>

هل لديك وكيل برمجة (Claude Code أو أي وكيل يستطيع استخدام الطرفية)؟ الخطوات: إنشاء البوت والضغط على Start فيه، ثم حفظ توكن البوت في ملف لا يحتاج وكيلك إلى قراءته أبدًا (لصق التوكن، ثم الضغط على Enter، ثم Ctrl-D):

<div dir="ltr">

```sh
mkdir -p ~/.config/aipager
rm -f ~/.config/aipager/bot-token
(umask 077 && cat > ~/.config/aipager/bot-token)
chmod 600 ~/.config/aipager/bot-token
```

</div>

ثم إرسال هذه الرسالة إلى وكيلك:

<div dir="ltr">

```text
Install aipager for me by following https://aipager.run/agent.md. My Telegram bot token is in ~/.config/aipager/bot-token and my Telegram user id is <your id>.
```

</div>

إن لم يكن معرّف مستخدمك في Telegram معروفًا لديك، فيكفي ذكر ذلك بدلًا منه؛ فالوكيل يستطيع العثور عليه. الدليل الذي يتبعه، بما في ذلك طريقة تسليم التوكن بأمان، هو [التثبيت بواسطة وكيل](install-with-an-agent.md). وللسكربتات، يضبط الأمر `aipager setup --token-file FILE --chat-id ID` aipager دون أي سؤال ([أمر setup](commands.md#command-line-aipager-setup-for-coding-agents)).

</details>

### <a id="other-ways-to-install"></a>طرق أخرى للتثبيت

<div dir="ltr">

```sh
uv tool install aipager                        # uv: يُنصح به على macOS، ويأتي بـ Python الخاص به
pipx install aipager                           # pipx
brew install dev-aly3n/tap/aipager             # Homebrew، على macOS وLinuxbrew (تُنظر الملاحظة أدناه)
nix profile install github:dev-aly3n/aipager   # Nix: لا يتضمن claude (يُنظر أدناه)
snap install aipager                           # Snap: عزل صارم، وclaude بداخله، ومجلدات العمل تحت ~/
```

</div>

ويمكن أيضًا تشغيله في [Docker](#docker)، ومعه Python وNode و`claude` و`dtach` في الداخل.

<details>
<summary><b>ملاحظة عن Homebrew على macOS 26 (Tahoe)</b></summary>

<br>

تعمل الوصفة عندما تتوافق حزمة `python@3.12` من Homebrew مع Command Line Tools الخاصة بـ Xcode لديك، لكنهما تفترقان من حين لآخر. على macOS 26 يفشل التثبيت بخطأ في الرمز `pyexpat _XML_SetAllocTrackerActivationThreshold` ([المشكلة في المصدر](https://github.com/Homebrew/homebrew-core/issues?q=_XML_SetAllocTrackerActivationThreshold)). تحديث Xcode وCommand Line Tools يحل المشكلة عادة، لكن مع `uv tool install aipager` لا تظهر أصلًا. تأخذ الوصفة `dtach` من Homebrew وتثبّت aipager في بيئة Python يديرها Homebrew.

</details>

### <a id="docker"></a>Docker

صورة مكتفية بذاتها فيها Python وNode و`claude` و`dtach`، مناسبة لخادم VPS أو جهاز NAS أو Raspberry Pi حين يُفضَّل ألا يكون Python أو Node على الكمبيوتر نفسه. تدعم عدة معماريات (amd64،&rlm; arm64).

<div dir="ltr">

```sh
# 1. تشغيل معالج الإعداد مرة واحدة (تفاعلي)
docker run --rm -it \
  -v "$HOME/.claude:/home/aipager/.claude" \
  -v aipager-config:/home/aipager/.config/aipager \
  ghcr.io/dev-aly3n/aipager:latest config

# 2. تشغيل aipager (في الخلفية، مع إعادة تشغيل تلقائية)
docker run -d --restart=unless-stopped --name aipager \
  -v "$HOME/.claude:/home/aipager/.claude" \
  -v aipager-config:/home/aipager/.config/aipager \
  -v "$PWD:/workspace" \
  ghcr.io/dev-aly3n/aipager:latest
```

</div>

المجلدات التي سيعدّلها Claude تُربط تحت &lrm;`/workspace`. ربط &lrm;`~/.claude` ينقل بيانات دخولك إلى Claude وسجل محادثاتك: لتسجيل الدخول يكفي تشغيل `claude` مرة واحدة على الكمبيوتر نفسه (خارج الحاوية)، أو `docker exec -it aipager claude` داخل الحاوية.

الوسوم: `latest`،&rlm; `1.10`،&rlm; `1.10.12` (واحد لكل إصدار بعينه وواحد لكل إصدار فرعي).

### <a id="nix"></a>Nix

<div dir="ltr">

```sh
nix run github:dev-aly3n/aipager -- --version
nix profile install github:dev-aly3n/aipager
```

</div>

يبني aipager من المصدر مع nixpkgs مثبّتة الإصدار. يوفّر Nix الأداة `dtach`، أما `claude` فلا، لذا يلزم تثبيته وحده (`nix profile install nixpkgs#nodejs && npm install -g @anthropic-ai/claude-code`، أو باتباع توثيق Anthropic).

<details>
<summary><b>الإعداد في NixOS وHome Manager</b></summary>

<br>

يُضاف aipager مدخلًا في flake، وتوضع حزمته في `environment.systemPackages`:

<div dir="ltr">

```nix
{
  inputs.aipager.url = "github:dev-aly3n/aipager";

  outputs = { self, nixpkgs, aipager, ... }: {
    nixosConfigurations.myhost = nixpkgs.lib.nixosSystem {
      modules = [({ pkgs, ... }: {
        environment.systemPackages = [
          aipager.packages.${pkgs.system}.default
        ];
      })];
    };
  };
}
```

</div>

بعدها ينشئ الأمر `aipager service install` وحدة مستخدم في systemd.

</details>

## <a id="everyday-use"></a>الاستخدام اليومي

### <a id="in-telegram"></a>في Telegram

| الأمر | الغرض |
|---|---|
| &lrm;`/status` | عرض جلسات هذه الدردشة، كل واحدة بحالتها وأزرارها. |
| &lrm;`/new x1` | بدء جلسة باسم x1. والأمر &lrm;`/new x1 fix the tests` يرسل أول رسالة أيضًا. |
| &lrm;`/x1` | جعل x1 الجلسة التي تذهب إليها رسائلك. والأمر &lrm;`/x1 <message>`&lrm; يرسل إليها رسالة مباشرة. |
| &lrm;`/stop` | قطع المهمة الجارية والتخلص مما في قائمة الانتظار. |
| &lrm;`/mode` | التبديل بين وضع «اسأل» والوضع التلقائي ووضع الوصول الكامل. |
| &lrm;`/app` | فتح Mini App. |
| &lrm;`/language` | اختيار اللغة التي يتحدث بها aipager في هذه الدردشة. |
| &lrm;`/update` | تحديث aipager وClaude Code ثم إعادة التشغيل في مكانه (للمشرفين). |
| &lrm;`/help` | دليل قصير حسب المهمة. |

كل أمر وزر وإعداد موجود في [أوامر البوت](commands.md).

### <a id="on-the-command-line"></a>في سطر الأوامر

<div dir="ltr">

```sh
aipager start                             # aipager نفسه، في الواجهة
aipager session dev                       # بدء جلسة باسم dev هنا، أو الاتصال بها
aipager session dev --continue            # متابعة آخر محادثة لـ Claude في هذا المجلد
aipager session dev -- --resume abc1234   # أي خيار آخر لـ claude يمرّ كما هو
aipager doctor                            # التحقق من التثبيت
```

</div>

لمغادرة جلسة دون إيقاف Claude: إغلاق الطرفية أو لوحة tmux. تبقى الجلسة تعمل، والأمر نفسه يعيد وصلك بها.

الأمر `aipager service install` يُبقي aipager يعمل في الخلفية: وحدة مستخدم في systemd على Linux (`~/.config/systemd/user/aipager.service`) أو وكيل launchd على macOS (`~/Library/LaunchAgents/com.aipager.daemon.plist`). وفي الحالتين يعمل aipager في مجلدك الرئيسي، حيث تبدأ الجلسة الجديدة ما لم يُختر مجلد آخر. وتديره الأوامر `aipager service start` و`stop` و`status` و`logs` و`uninstall`.

## <a id="security"></a>الأمان

- **لا خادم لـ aipager.** يتحدث aipager مع Bot API في Telegram برمز البوت الخاص بك. لا يوجد حساب في aipager ولا خدمة لـ aipager.
- **لا منفذ مفتوح.** لا يستمع aipager إلا على واجهة loopback. ويخرج Mini App عبر نفق Cloudflare يجب أن يحمل فيه كل طلب توقيع Telegram، والأمر `aipager miniapp disable` يوقفه.
- **كل إجابة مسجّلة.** كل «سماح» و«رفض» وكل إجابة تُضاف إلى &lrm;`~/.claude/aipager-audit.jsonl`، ومعها في المجموعة اسم من ضغطها.
- **القرار ما زال لـ Claude Code.** إعدادات Claude Code لديك تحدد ما يجب السؤال عنه. أما aipager فينقل السؤال فقط ولا يرفع صلاحياته أبدًا: لا sudo، وكل شيء يعمل بمستخدمك أنت.

الصورة الكاملة، بما في ذلك ما يحمي بيانات دخولك إلى Claude، في [نموذج الأمان](security.md).

## <a id="faq"></a>أسئلة شائعة

<details>
<summary><b>ما الفرق بينه وبين تطبيقات Claude على الهاتف؟</b></summary>

<br>

تطبيقات Claude تتحدث مع المساعد الذي تستضيفه Anthropic. أما aipager فيوصلك بجلسة Claude Code تعمل على كمبيوترك أنت: مستودعك، وأدواتك، وبيئتك.

</details>

<details>
<summary><b>هل تغادر شيفرتي كمبيوتري؟</b></summary>

<br>

لا يرسل aipager إلى Telegram إلا ما يظهر في دردشاتك، بتوكن البوت الخاص بك؛ ولا يوجد أي خادم لـ aipager في الوسط. أما Claude Code نفسه فيتحدث مع Anthropic كعادته.

</details>

<details>
<summary><b>ما هو dtach؟</b></summary>

<br>

برنامج صغير يفصل البرنامج عن الطرفية. يُبقي Claude Code يعمل بعد إغلاق الطرفية أو انقطاع SSH، فالإجابة المرسلة بعد ساعة تصل إلى جلسة ما زالت تعمل. ويأتي مع aipager.

</details>

<details>
<summary><b>وماذا لو انحرف Claude عن المسار؟</b></summary>

<br>

الطلبات تنتظر ضغطتك، والأمر &lrm;`/stop` يقطع المهمة ويتخلص من كل ما في قائمة الانتظار، والأمر &lrm;`/kill` ينهي الجلسة، وأزرار المهمة المنتهية ترفض.

</details>

<details>
<summary><b>كيف أحدّثه؟</b></summary>

<br>

يكفي إرسال &lrm;`/update`: يتحقق من aipager وClaude Code ويثبّت الجديد، ثم يعيد زر «🔄 إعادة التشغيل الآن» تشغيل aipager، سواء كان يعمل خدمةً أم لا. وتبقى جلساتك تعمل طوال ذلك. وفي سطر الأوامر، يحدّث `aipager update` عبر المثبّت الذي ثبّت aipager.

</details>

<details>
<summary><b>أستخدم Bedrock أو Vertex. هل تعمل أزرار النموذج؟</b></summary>

<br>

قائمة **النموذج** في لوحة المفاتيح وMini App يعرضان الأسماء المستعارة لعائلات Claude Code (`sonnet` و`opus` و`haiku` و`fable` و`opusplan`)، ومعها `opus[1m]`، أي Opus مع سياق &lrm;1M. في Anthropic API يشير الاسم المستعار إلى أحدث نموذج في عائلته. وفي Bedrock وVertex قد يشير الاسم نفسه إلى إصدار أقدم، بحسب ما يقدمه مزوّدك؛ ولاختيار نموذج بعينه: إرسال &lrm;`/model <full-id>`&lrm;.

</details>

<details>
<summary><b>أستخدم مفتاح API أو بوابة (gateway) أو مزوّدًا آخر. هل يعمل aipager؟</b></summary>

<br>

نعم. يشغّل aipager برنامج Claude Code كما هو مُعَدّ لديك، ويجيب عن الأسئلة التي يطرحها Claude Code عند البدء (المجلد، ومفتاح API، وشاشات التشغيل الأول) حتى لا تتوقف عندها جلسة بدأت من Telegram. مكان الإعدادات: قسم `env` من &lrm;`~/.claude/settings.json`، أو &lrm;`~/.config/aipager/daemon.env` (سطر `KEY=value` واحد لكل إعداد، من دون علامات اقتباس). تتبع أزرار Opus وSonnet وHaiku القيم `ANTHROPIC_DEFAULT_OPUS_MODEL` و`ANTHROPIC_DEFAULT_SONNET_MODEL` و`ANTHROPIC_DEFAULT_HAIKU_MODEL`، ويمكن كتابة اسم أي نموذج آخر. لا تدعم Anthropic برنامج Claude Code إلا مع نماذج Claude. التفاصيل في [حل المشكلات](troubleshooting.md#using-an-api-key-a-gateway-or-another-provider).

</details>

<details>
<summary><b>كم يكلّف؟</b></summary>

<br>

لا شيء. aipager مرخّص بترخيص MIT، والبوت ملكك، ويواصل Claude Code استخدام الخطة أو المفتاح الذي يستخدمه أصلًا.

</details>

## <a id="documentation"></a>التوثيق

| الصفحة | محتواها |
|---|---|
| [أوامر البوت](commands.md) | كل أمر وزر وإعداد وخيار في سطر الأوامر |
| [وضع الفريق والمجموعات](groups.md) | الأدوار، والمجلدات الجذرية، ومن يحق له الضغط على ماذا، ونموذج الثقة |
| [نموذج الأمان](security.md) | حدود الثقة، والأسرار، وسجل التدقيق، والشبكة |
| [أحداث الهوك](hooks.md) | ما يفعله كل هوك من هوكات Claude Code في aipager |
| [البنية](architecture.md) | أجزاء aipager وملفاته ومقابسه |
| [حل المشكلات](troubleshooting.md) | الأمر `aipager doctor` وحلول المشكلات الشائعة |
| [تقارير المشكلات](problem-reports.md) | ما يحتويه التقرير، ومتى يعرض aipager إرساله |
| [التثبيت بواسطة وكيل](install-with-an-agent.md) | الدليل الذي يتبعه وكيل البرمجة |

## <a id="contributing"></a>المساهمة

<div dir="ltr">

```sh
git clone https://github.com/dev-aly3n/aipager.git && cd aipager
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
systemd-run --user --scope -q -p MemoryMax=2G -p MemorySwapMax=0 \
  .venv/bin/python -m pytest -q -p no:cacheprovider
ruff check aipager tests
```

</div>

تأتي الأداة `dtach` مع الاعتمادية `dtach-bin`، فلا حاجة إلى شيء آخر. تُشغَّل الاختبارات مع حد للذاكرة كما في الأعلى (على macOS دون `systemd-run`): وإلا فقد يستولي اختبار خرج عن السيطرة على ذاكرة الجهاز كلها. وطريقة إصدار النسخ مشروحة في [CONTRIBUTING.md](../../../CONTRIBUTING.md).

## <a id="license"></a>الترخيص

ترخيص MIT؛ النص الكامل في [LICENSE](../../../LICENSE).

<br>

<div align="center">
<a href="https://aipager.run"><img src="https://raw.githubusercontent.com/dev-aly3n/aipager/main/docs/assets/logo.png" width="32" height="32" alt=""></a>
<br>
<sub><a href="https://aipager.run">aipager.run</a></sub>
</div>

</div>
