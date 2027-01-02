---
name: منظومة بينة الذكي للحوادث المرورية
description: واجهة تشغيل عربية فاتحة لإعداد تقرير الحادث والكروكي ثم طباعة A4.
colors:
  primary: "#155e95"
  primary-deep: "#0f4c81"
  accent-sky: "#0284c7"
  accent-sky-soft: "#e0f2fe"
  accent-sky-ink: "#0c4a6e"
  ink: "#0f172a"
  ink-muted: "#334155"
  ink-soft: "#475569"
  canvas: "#f4f7fb"
  surface: "#ffffff"
  surface-muted: "#f8fafc"
  surface-tint: "#e8eef6"
  line: "#dbe3ee"
  line-strong: "#e2e8f0"
  warning-bg: "#fffbeb"
  warning-line: "#fcd34d"
  warning-ink: "#92400e"
  danger-bg: "#fff5f5"
  danger-line: "#fecaca"
  danger-ink: "#991b1b"
  print-preview-bg: "#e5e7eb"
typography:
  display:
    fontFamily: "Tajawal, Tahoma, Arial, sans-serif"
    fontSize: "1.28rem"
    fontWeight: 800
    lineHeight: 1.45
  headline:
    fontFamily: "Tajawal, Tahoma, Arial, sans-serif"
    fontSize: "1.15rem"
    fontWeight: 800
    lineHeight: 1.4
  title:
    fontFamily: "Tajawal, Tahoma, Arial, sans-serif"
    fontSize: "1rem"
    fontWeight: 800
    lineHeight: 1.4
  body:
    fontFamily: "Tajawal, Tahoma, Arial, sans-serif"
    fontSize: "0.95rem"
    fontWeight: 400
    lineHeight: 1.6
  label:
    fontFamily: "Tajawal, Tahoma, Arial, sans-serif"
    fontSize: "0.9rem"
    fontWeight: 700
    lineHeight: 1.4
rounded:
  sm: "10px"
  md: "12px"
  lg: "14px"
  xl: "18px"
spacing:
  xs: "6px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "22px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    rounded: "{rounded.sm}"
    padding: "8px 14px"
  button-primary-hover:
    backgroundColor: "{colors.primary-deep}"
    textColor: "{colors.surface}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "8px 14px"
  button-reset:
    backgroundColor: "{colors.warning-bg}"
    textColor: "{colors.warning-ink}"
    rounded: "{rounded.md}"
  button-danger:
    backgroundColor: "{colors.danger-bg}"
    textColor: "{colors.danger-ink}"
    rounded: "{rounded.sm}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
  chip:
    backgroundColor: "{colors.accent-sky-soft}"
    textColor: "{colors.accent-sky-ink}"
    rounded: "{rounded.sm}"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
    padding: "14px 16px"
  login-card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.xl}"
    padding: "26px 22px 22px"
    width: "420px"
---

# Design System: منظومة بينة الذكي للحوادث المرورية

## Overview

**Creative North Star: "مكتب المحقق"**

الواجهة شاشة عمل لقسم مرور: خلفية فاتحة، بطاقات بيضاء، ونص داكن يُقرأ بسرعة أثناء تعبئة التقرير. الاتجاه عربي من اليمين إلى اليسار، والخط Tajawal يحمل العناوين والحقول والأزرار. الأزرق الرسمي يحدد الإجراء الحالي والتبويب النشط دون أن يطغى على بيانات الحادث.

الطباعة سطح مستقل: ورقة A4 بيضاء بهوامش ثابتة، ولا تُنقل إليها ألوان الشاشة أو ظلال البطاقات. أي عمل لاحق يحافظ على الواجهة العربية، وسير العمل الحالي، وصلاحيات الأقسام، وقالب الطباعة.

**Key Characteristics:**
- خلفية `#f4f7fb` وبطاقات بيضاء بحد `#dbe3ee`
- أزرق أساسي `#155e95` للإجراء النشط والتبويب المحدد
- خط Tajawal واتجاه RTL على الشاشة
- كثافة تشغيلية: حقول كثيرة، تبويبات أربع، وشريط أوامر أعلى الصفحة
- ورقة A4 للمعاينة والطباعة بعرض `210mm` وارتفاع `295mm`

## Colors

لوحة تشغيل فاتحة؛ الأزرق للحالة النشطة، والرمادي المزرق للحدود والأسطح الثانوية.

### Primary
- **أزرق المحقق** (`#155e95`): الأزرار الأساسية، التبويب المحدد، وحدود التركيز.
- **أزرق عميق** (`#0f4c81`): تمرير الزر الأساسي ونص شارة الحالة.

### Secondary
- **سماوي الوسم** (`#0284c7`): حد وسوم المواد وحد زر القائمة.
- **سماوي فاتح** (`#e0f2fe`): خلفية وسوم المواد وخيار القائمة عند التمرير.
- **حبر الوسم** (`#0c4a6e`): نص الوسوم.

### Neutral
- **حبر النص** (`#0f172a`): النص الأساسي على الشاشة.
- **حبر ثانوي** (`#334155` / `#475569`): وصف بوابة الدخول وعناوين الصيانة.
- **قماش الصفحة** (`#f4f7fb`): خلفية التطبيق.
- **سطح البطاقة** (`#ffffff`): الحقول، القوائم، الشريط الجانبي، وبطاقات الأدوار.
- **سطح خافت** (`#f8fafc` / `#e8eef6`): رؤوس الموسّعات، خلفية النموذج، والشارات.
- **خط الفصل** (`#dbe3ee`): حدود البطاقات والحقول.

### Named Rules
**The Screen-Only Color Rule.** ألوان الشاشة تعيش داخل `@media screen`. ورقة A4 تبقى بيضاء بحبر داكن وهوامش الطباعة الحالية.

**The Active Blue Rule.** الأزرق `#155e95` يظهر على الإجراء الأساسي والتبويب المحدد فقط، ولا يُستخدم كخلفية عامة للصفحة.

## Typography

**Display Font:** Tajawal مع Tahoma وArial
**Body Font:** Tajawal مع Tahoma وArial
**Label Font:** Tajawal مع Tajawal نفسها بوزن أثقل

الخط عربي تشغيلي بلا زخرفة عرض. العناوين أثقل من النص، والحقول تبقى مقروءة عند 16px على بوابة الدخول حتى لا يكبّر الجوال الصفحة عند التركيز.

### Hierarchy
- **Display** (800، `1.28rem`، 1.45): عنوان بوابة الدخول.
- **Headline** (800، حوالي `1.15rem`): عناوين الأقسام داخل الصفحة.
- **Title** (800، `1rem`): عناوين البطاقات وشريط الأوامر.
- **Body** (400، `0.95rem`، 1.6): النصوص المساعدة ووصف البوابة.
- **Label** (700، `0.9rem`): تسميات الحقول والأزرار والتبويبات.

## Layout

التخطيط عريض (`layout="wide"`) باتجاه RTL. الشريط الجانبي أبيض على يمين الشاشة في القراءة العربية، والمحتوى يمتد بعرض الصفحة. شريط الأوامر أعلى المحتوى، ثم شريط الخطوات الأربع: عمودان تحت 960px وأربعة أعمدة فوق ذلك.

الإيقاع المتكرر 6 / 8 / 12 / 16 بكسل. بطاقة الدخول بعرض أقصى 420px في الوسط. صفوف الحذف تحفظ زر 44px، وقائمة الطرف المشترك بعرض 132px على الجوال حتى 768px.

ورقة المعاينة ثابتة عند `210mm` ولا تتبع شبكة الشاشة.

## Elevation & Depth

العمق خفيف وتشغيلي: حد رمادي ثم ظل قصير. لا هالات ملونة على الشاشة الحالية.

### Shadow Vocabulary
- **بطاقة الدخول** (`0 12px 28px rgba(15, 23, 42, 0.08)`): ترفع بطاقة PIN عن القماش.
- **بطاقة العمل** (`0 2px 8px rgba(15, 23, 42, 0.04)`): فصل خفيف للحاويات.
- **شريط الأوامر** (`0 3px 12px rgba(15, 23, 42, 0.05)`): تمييز الشريط دون طبقة ثقيلة.
- **الزر الأساسي** (`0 3px 10px rgba(21, 94, 149, 0.2)`): عمق محدود لزر الحفظ.

### Named Rules
**The Quiet Depth Rule.** الظل يفصل السطح عن القماش. الحدود `#dbe3ee` هي الإشارة الأولى، والظل يأتي بعدها.

## Shapes

الزوايا منحنية باعتدال: 10px للحقول والتبويبات، 12px لأزرار الشريط، 14px للبطاقات والموسّعات، 18px لبطاقة الدخول. الحدود كاملة حول السطح. بعض الحاويات القائمة تستخدم شريطاً أيمن بلون أزرق كعلامة قسم، وهذا جزء من الشكل الحالي لا يُنقل إلى الطباعة.

## Components

### Buttons
الأزرار الأساسية زرقاء بنص أبيض ووزن 800. الثانوية بيضاء بحد `#dbe3ee` ونص داكن. زر إعادة الضبط كهرماني فاتح. أزرار الحذف والخروج حمراء فاتحة. الحد الأدنى للمس 40px في الصفوف، و44px لزر الحذف ودخول البوابة، و48px لأزرار شريط الأوامر.

### Chips
وسوم المواد سماوية فاتحة بحد `#0284c7` ونص `#0c4a6e`، تلتف على أكثر من سطر عند الحاجة.

### Cards / Containers
البطاقات بيضاء بحد `#dbe3ee` ونصف قطر 14px. بطاقة الدخول أوسع استدارة وظلاً. بطاقات أدوار المعدّين `#f8fbff`.

### Inputs / Fields
الحقول بيضاء بنص داكن وحد `#dbe3ee`. عند التركيز يصبح الحد `#155e95` مع حلقة `rgba(21, 94, 149, 0.12)`. القوائم المنسدلة بيضاء بنص داكن ومحاذاة يمين.

### Navigation
التنقل بين المراحل شريط اختيار من أربع خطوات. الخطوة المحددة زرقاء بنص أبيض. الشريط الجانبي يحمل هوية القسم وإعدادات المعدّين.

### Login Gate
بطاقة بيضاء وسط قماش فاتح، شعار المرور، عنوان المنظومة، حقل PIN، وزر دخول بعرض كامل. القائمة الجانبية مخفية في هذه الشاشة.

### A4 Report Sheet
سطح مستقل: Tajawal، اتجاه RTL، عرض 210mm، ارتفاع الورقة 295mm، وهوامش الطباعة الحالية. المعاينة على الشاشة قد تظهر خلفية `#e5e7eb` حول الورقة، والطباعة تلغي أزرار الشاشة.

## Do's and Don'ts

### Do:
- **Do** أبقِ قواعد الشاشة داخل `@media screen` حتى لا تمس `@media print` أو `@page`.
- **Do** حافظ على الاتجاه RTL والنص العربي في الحقول والقوائم والتبويبات.
- **Do** استخدم `#155e95` للإجراء النشط و`#0f172a` للنص على الأسطح الفاتحة.
- **Do** أبقِ ورقة A4 بعرض `210mm` وهوامش الطباعة الحالية.
- **Do** احفظ أيقونات Material Symbols بخطها واتجاه LTR حتى لا تنقلب مع النص.

### Don't:
- **Don't** تغيّر قالب تقرير A4 أو هوامش الطباعة أو قواعد `@media print`.
- **Don't** تفرض خطاً عاماً على كل العناصر إذا كان ذلك يكسر أيقونات الواجهة.
- **Don't** تُدخل ألوان الشاشة أو ظلال البطاقات إلى ورقة الطباعة.
- **Don't** تغيّر سير العمل الحالي أو صلاحيات دخول الأقسام من أجل الشكل.
- **Don't** تستخدم نصاً فاتحاً على خلفية فاتحة أو نصاً داكناً على التبويب الأزرق المحدد.
