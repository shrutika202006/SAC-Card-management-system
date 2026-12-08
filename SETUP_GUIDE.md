# SAC Management System — पूर्ण Setup आणि वापर Guide

Sharadabai Pawar Mahila Arts, Commerce and Science College
Student Academic Card (SAC) Portal

---

## भाग 1: computer वर आधी काय हवे (एकदाच)

| Software | कुठून | लक्षात ठेवा |
|---|---|---|
| **Python 3.10 किंवा नवीन** | https://www.python.org/downloads/ | Install करताना **"Add python.exe to PATH"** ✔ करा |
| **Git** | https://git-scm.com/download/win | सगळे पर्याय default ठेवा |
| **VS Code** (optional) | https://code.visualstudio.com/ | code बघायला / बदलायला |

---

## भाग 2: Project computer वर आणणे (एकदाच)

**Project आधीपासून असेल तर** हा भाग सोडा आणि भाग 3 वर जा.

नसेल तर: VS Code उघडा → `` Ctrl + ` `` (Terminal) → हे चालवा:

```powershell
cd "$HOME\Desktop"
git clone https://github.com/shrutika202006/SAC-Card-management-system.git
cd SAC-Card-management-system
```

---

## भाग 3: App चालू करणे — फक्त double-click ✅

Project folder मधली **`start.bat`** file **double-click** करा.

ती आपोआप हे 5 steps करते:

| Step | काय होते |
|---|---|
| 1 | GitHub वरून नवीन code घेते (`git pull`) |
| 2 | Python आहे का ते तपासते |
| 3 | लागणारे packages install करते (पहिल्यांदा 2–5 मिनिटे) |
| 4 | Email settings तपासते — **पहिल्यांदा** `sac.by.shrutika20@gmail.com` चा **16 अक्षरी Gmail App Password** विचारते. Paste करून Enter दाबा. (नको असेल तर नुसतेच Enter — मग Forgot Password teacher reset ने चालेल.) |
| 5 | App चालू करते आणि browser मध्ये **http://127.0.0.1:5000** उघडते |

App बंद करायचा: त्या काळ्या window मध्ये **Ctrl + C**.
पुढच्या वेळी: पुन्हा **`start.bat`** double-click — एवढेच.

> VS Code Terminal मधून चालवायचे असेल तर:
> ```powershell
> .\start.bat
> ```

---

## भाग 4: Login IDs

| कोण | Login page | Username / Email | Password |
|---|---|---|---|
| **Admin** | http://127.0.0.1:5000/admin/login | `admin` | `admin@123` |
| **Teacher** | http://127.0.0.1:5000/teacher/login | `teacher` | `teacher@123` |
| **Student** | http://127.0.0.1:5000/register | स्वतः नवीन account बनवा | स्वतः ठेवलेला |

`admin` आणि `teacher` यांना **सगळ्या classes** चे students दिसतात.
⚠️ हे सोपे passwords फक्त computer वरील testing साठी आहेत.

### Class-wise Teacher Logins (22) — प्रत्येक teacher ला फक्त स्वतःचा वर्ग दिसतो

Login page: `/teacher/login`. पहिला password **random** असतो आणि तो फक्त Admin ला दिसतो
(Admin → **Teacher Accounts** → Reset password). पहिल्या login ला teacher नवीन password (किमान 12 अक्षरे) ठेवतो.
⚠️ Passwords कधीही या guide मध्ये किंवा GitHub वर लिहू नका — हा repo public आहे.

| Faculty | FY | SY | TY | Fourth Year |
|---|---|---|---|---|
| Home Science | `fyhomesciencesac` | `syhomesciencesac` | `tyhomesciencesac` | — |
| B.A. | `fybasac` | `sybasac` | `tybasac` | — |
| B.Com. | `fybcomsac` | `sybcomsac` | `tybcomsac` | — |
| BCA | `fybcasac` | `sybcasac` | `tybcasac` | — |
| BCS | `fybcssac` | `sybcssac` | `tybcssac` | `fourthyearbcssac` |
| B.Sc. | `fybscsac` | `sybscsac` | `tybscsac` | — |
| B.Voc. | `fybvocsac` | `sybvocsac` | `tybvocsac` | — |

Teacher password विसरला तर: Admin → **Teacher Accounts** → Reset password.

### Semester mapping

Student ला फक्त त्याच्या वर्षाचे **Semester 1 / Semester 2** दिसतात; database मध्ये खरे university semester save होतात:
FY → I, II · SY → III, IV · TY → V, VI · Fourth Year → VII, VIII.

### Subjects

Class teacher → **Subject Management** मध्ये subjects (नाव, course code, credits) add करतो.
त्या वर्गाच्या students च्या SAC card मध्ये ते आपोआप येतात. आधी submit/approve झालेल्या cards मधले subjects बदलत नाहीत.

---

## भाग 5: पहिल्यांदा Admin ने करायचे (एकदाच)

1. Admin login करा.
2. डावीकडे **SPPU Syllabus** → **NEP 2024 Pattern** उघडा.
3. वर **Coverage** मध्ये **FYBCS I, II** आणि **SYBCS III, IV** वर एकेक click करा → subjects official SPPU PDF शी जुळवा → **Verify** दाबा.
4. वर **Publish pattern** दाबा.

आता BSc CS चे students subjects आपोआप पाहू शकतील.
इतर classes साठी: **Excel template** download करा → SPPU PDF मधून subjects भरा → **Import file** → Verify → Publish.

---

## भाग 6: Process कसा चालतो

### Student
1. **Register** (`/register`) → नाव, email, password
2. **My Profile** → फोटो (mobile वरूनही चालतो), मराठी नाव, आई-वडिलांचे नाव, roll no., mobile, पत्ता
3. **Create New SAC Card** → class, वर्ष, semester (subjects चा preview लगेच दिसतो)
4. **Application** → admission, fees, scholarship, signature
5. **Subjects** → compulsory आपोआप; optional मधून एक निवडा (उदा. SYBCS Minor: Mathematics **किंवा** Electronics)
6. **Submit** → status: *Pending Approval*
7. मंजुरीनंतर → **SAC Card PDF download**
8. पुढच्या semester ला त्याच account ने नवीन card (पुन्हा register नको)

### Teacher
1. Dashboard वर अर्ज दिसतात
2. अर्ज उघडा → **Approve** (admin कडे जातो) / **Reject** (कारण लिहा) / **Request correction**
3. **Password Requests** → email नसलेल्या students ना temporary password
4. **Download Excel** → students ची यादी

### Admin
1. Teacher-approved अर्जाला **Final Admin Approval** → card *Approved* → PDF मिळते
2. Dashboard: आकडेवारी, **Export Excel**, **PDF report**
3. **Archive / Restore / Delete** (फक्त archived cards delete होतात)
4. **SPPU Syllabus**: import → verify → publish
5. **Student Records → Reset password**

### Password विसरला तर
1. Student Login → **Forgot password?** → registered email
2. त्याच email वर `sac.by.shrutika20@gmail.com` कडून **6 अंकी OTP** (5 मिनिटे)
3. OTP टाका → नवीन password → "password बदलला" सूचना mail
4. Email मिळत नसेल तर teacher/admin **Reset password** ने temporary password देतात

---

## भाग 7: Code बदलल्यानंतर GitHub वर पाठवणे

VS Code Terminal मध्ये (project folder मध्ये):

```powershell
git add .
git commit -m "काय बदलले ते थोडक्यात"
git push
```

Push केल्यावर 1–2 मिनिटांत **live site आपोआप update** होते.

---

## भाग 8: Online (live) site

**https://sac-card-management-system.vercel.app** — कोणालाही share करता येते, install काहीच लागत नाही.

| कोण | Username / Email | Password |
|---|---|---|
| Admin | `admin` | Admin ने स्वतः ठेवलेला (कुठेही लिहू नका) |
| Teacher (सगळे वर्ग) | `teacher` | Admin कडून मिळालेला, पहिल्या login ला बदलायचा |
| Class teacher | भाग 4 मधील 22 usernames | Admin कडून मिळालेला, पहिल्या login ला बदलायचा |

5 वेळा चुकीचा password टाकल्यास ते account 15 मिनिटे lock होते.

Live site चा data कायमच्या PostgreSQL database मध्ये राहतो.

---

## भाग 9: Error आली तर

| Error | उपाय |
|---|---|
| `Python is not installed` | भाग 1 प्रमाणे Python install करा ("Add to PATH" ✔), मग start.bat पुन्हा |
| `git pull failed` | VS Code मध्ये तुमचे बदल commit करा, किंवा screenshot पाठवा |
| `Package installation failed` | Internet तपासा, start.bat पुन्हा चालवा |
| `Address already in use` / port 5000 | आधीची app window शोधून **Ctrl + C**, मग पुन्हा start.bat |
| Forgot Password: "email could not be sent" | `SAC_Management_System\.env` मधला `SMTP_PASSWORD` चुकीचा — `.env` मधून ती ओळ काढा आणि start.bat पुन्हा चालवा (पुन्हा विचारेल) |
| Browser मध्ये जुने design | **Ctrl + F5** |
| Student ला subjects दिसत नाहीत ("Pending Syllabus Verification") | भाग 5 — Admin ने verify + publish करा |
