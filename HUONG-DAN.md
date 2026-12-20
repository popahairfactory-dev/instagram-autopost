# Hướng dẫn cài đặt tự động đăng bài Instagram

**2 tài khoản:** popahair_vietnam và sally_popahairvietnam. **Mỗi tài khoản 3 bài/ngày.**

Hệ thống chạy miễn phí trên GitHub, không cần bật máy tính. Mỗi lần chạy, nó:
1. Lấy video/ảnh tiếp theo trong thư mục Google Drive "Video đăng insta cho claude".
2. Tự chuyển định dạng cho đúng chuẩn Instagram (video thành Reels, ảnh thành JPEG).
3. Tự viết caption tiếng Anh. Caption được bốc ngẫu nhiên từ kho hơn 100 câu, không lặp lại cho tới khi dùng hết kho.
4. Mỗi bài có đúng 5 hashtag: luôn có **#popahair #vietnamesehumanhair**, cộng thêm 3 hashtag đúng với sản phẩm trong video (wig, hair bundle hoặc closure & frontal).
5. Đăng bằng **API chính thức của Instagram**, nên không bị khóa tài khoản như phần mềm bot.

**Giờ đăng (giờ Việt Nam):** 20:00, 01:00 và 07:00, đúng lúc khách ở Mỹ, châu Âu và châu Phi đang online.

---

## Bước 1. Tạo ứng dụng Meta để lấy mã đăng bài (token)
1. Vào https://developers.facebook.com bằng máy tính, đăng nhập Facebook, bấm **My Apps**, rồi **Create App**.
2. Ở phần chọn mục đích (use case), chọn **Manage messaging & content on Instagram**. Đặt tên tùy ý, ví dụ "Popahair Autopost".
3. Trong ứng dụng, vào **Instagram**, chọn **API setup with Instagram login**.
4. Vào **App roles**, chọn **Roles**, **Add People**, chọn **Instagram Tester**, nhập `popahair_vietnam`. Làm lại với `sally_popahairvietnam`.
5. Mở instagram.com trên máy tính, đăng nhập từng tài khoản, vào **Cài đặt**, **Ứng dụng và trang web**, **Lời mời của người kiểm tra**, bấm **Chấp nhận**.
6. Quay lại trang **API setup with Instagram login**, mục **Generate access tokens**, bấm **Add account**, đăng nhập `popahair_vietnam`, rồi bấm **Generate token**. Sao chép dãy mã dài này. Làm lại cho `sally_popahairvietnam`.

> ⚠️ Mã token giống mật khẩu. **Không gửi cho ai, kể cả gửi vào khung chat.** Chỉ dán vào GitHub ở Bước 2.

## Bước 2. Đưa hệ thống lên GitHub
1. Tạo tài khoản miễn phí tại https://github.com/signup.
2. Bấm **+** (góc trên bên phải), chọn **New repository**. Đặt tên `instagram-autopost`, chọn **Public** (bắt buộc, để Instagram tải được video). Bấm **Create repository**.
3. Bấm **uploading an existing file**, giải nén file zip, kéo thả **toàn bộ** nội dung vào (kể cả thư mục `.github`). Bấm **Commit changes**.
   - Nếu không thấy thư mục `.github` (do bị ẩn): trên Mac bấm `Cmd + Shift + .`, trên Windows bật **Hiển thị mục ẩn**.
4. Vào **Settings**, **Secrets and variables**, **Actions**, bấm **New repository secret** và tạo 2 mục:
   - Tên `IG_TOKEN_POPAHAIR`, giá trị là mã của popahair_vietnam.
   - Tên `IG_TOKEN_SALLY`, giá trị là mã của sally_popahairvietnam.

## Bước 3. Chạy thử
Vào tab **Actions**. Nếu GitHub hỏi, bấm **I understand my workflows, go ahead and enable them**. Chọn **Post to Instagram**, bấm **Run workflow**. Sau 2-5 phút, mở Instagram kiểm tra. Nếu thấy dấu ❌ đỏ, bấm vào xem rồi chụp màn hình gửi lại.

## Bước 4. Tự gia hạn mã (để chạy mãi không dừng)
Mã Instagram hết hạn sau 60 ngày. Hệ thống tự gia hạn mỗi thứ Hai nếu anh thêm một mã GitHub:
1. Vào https://github.com/settings/personal-access-tokens/new, đặt tên "autopost", ở **Repository access** chọn **Only select repositories**, chọn `instagram-autopost`.
2. Ở **Permissions**, mục **Secrets**, chọn **Read and write**. Bấm **Generate token**, sao chép mã.
3. Thêm vào Secrets (như Bước 2.4) với tên `GH_PAT`.

---

## Thêm video/ảnh mới
- **Chia video theo sản phẩm:** trong thư mục Drive, tạo 3 thư mục con tên là **Wig**, **Hair Bundle** và **Closure Frontal**. Bỏ video tóc giả vào Wig, video bó tóc vào Hair Bundle, video closure/frontal vào Closure Frontal. Hệ thống nhìn tên thư mục để chọn hashtag và lời giới thiệu đúng sản phẩm.
- **Kiểu tóc:** trong mỗi thư mục sản phẩm, tạo thêm thư mục con theo kiểu tóc: **Bone Straight**, **Body Wave**, **Deep Wave**, **Curly**. Ví dụ: `Hair Bundle/Body Wave`. Hệ thống sẽ dùng đúng hashtag kiểu tóc (#bodywave...) và chỉ ghép các video cùng sản phẩm, cùng kiểu tóc với nhau. Không có thư mục kiểu tóc thì hệ thống không nhắc kiểu tóc nào.
- File để ngoài, không nằm trong thư mục sản phẩm nào, sẽ dùng caption và hashtag chung, không nhắc wig/bundle/kiểu tóc. Nên xếp hết file vào thư mục để bài đăng chính xác nhất.
- **Nhạc nền:** tạo thêm thư mục con tên **Music** trong Drive, bỏ vào các file nhạc .mp3 **miễn phí bản quyền** (tải ở YouTube Audio Library hoặc pixabay.com/music). Mỗi video sẽ được ghép 1 bài, xoay vòng không lặp. Tiếng gốc của video vẫn giữ nhưng nhỏ lại. Không có thư mục Music thì video giữ nguyên tiếng gốc.
- Chỉ cần bỏ thêm video/ảnh vào thư mục Google Drive. Không cần làm gì trên GitHub.
- Thư mục phải luôn để chế độ chia sẻ **"Bất kỳ ai có đường liên kết"** (như hiện tại).
- Video: dài từ 3 giây đến 15 phút, quay dọc là đẹp nhất. Ảnh: jpg, png hoặc ảnh iPhone đều được.
- Nếu có nhiều file, nên chia thành các thư mục con bên trong, mỗi thư mục khoảng 50 file trở xuống.
- **Cần bao nhiêu file?** Mỗi tài khoản đăng hết file mới trước. Khi hết file mới, một file chỉ được đăng lại sau 7 ngày. Nếu không còn file nào đủ điều kiện, lượt đó bỏ qua để tránh spam. Muốn đăng đều 3 bài/ngày thì cần khoảng **20 video/ảnh mới mỗi tuần**.

## Tự dựng video
Mỗi bài là 1 Reel mới khoảng 11-12 giây, hệ thống tự dựng từ **4 video/ảnh cùng một sản phẩm** trong Drive:
- Hệ thống tự "xem" từng video và chọn đoạn **nét nhất, đủ sáng, không rung** để dùng. Ảnh được làm hiệu ứng phóng to/thu nhỏ chậm.
- Nếu có nhạc, hệ thống dò nhịp (beat) và **chuyển cảnh đúng nhịp nhạc**.
- **Video dài từ 8 giây trở lên** được làm thành Reel riêng, giữ gần như nguyên vẹn: chỉ bỏ đoạn mờ, tối, đứng hình. Tối đa 40 giây. Tất cả chuyển sang khổ dọc 1080x1920.
- Chuyển cảnh mượt, chỉnh màu nhẹ cho tươi, ghép nhạc nền từ thư mục Music.
- Chữ: tiêu đề lớn ở trên (5 giây đầu), tên sản phẩm chữ vàng, thương hiệu POPAHAIR VIETNAM ở dưới, và màn kết "DM US TO ORDER".
- Mỗi Reel dùng 4 file, 3 Reel/ngày nên cần khoảng **12 file mới mỗi ngày cho mỗi tài khoản**, hoặc ít nhất 30-40 file để xoay vòng (mỗi file chỉ dùng lại sau 7 ngày).

Cài đặt trong `config.json`: `clips_per_reel` (số file mỗi Reel), `montage: false` (đăng từng file riêng như cũ), `video_text: false` (tắt chữ), `brand_text` (chữ thương hiệu).

## Thay đổi
- **Caption:** sửa file `captions.json` (bấm ✏️ trên GitHub). `hooks` là câu mở đầu, `bodies` là phần giới thiệu, `cta` là lời kêu gọi mua, `hashtag_sets` là các bộ 3 hashtag chung. Phần `products` chứa hashtag và lời giới thiệu riêng cho từng sản phẩm.
- **Hashtag bắt buộc:** sửa `required_hashtags` trong `config.json`.
- **Giờ đăng / số bài mỗi ngày:** sửa `.github/workflows/post.yml`. Mỗi dòng `cron` là một bài/ngày, giờ ghi theo UTC (giờ Việt Nam trừ 7).
- **Thời gian chờ trước khi đăng lại một file:** sửa `repeat_after_days` trong `config.json`.
