# Xử lý sự cố

<!-- i18n-source: docs/troubleshooting.md @ 28363ea9 -->

> Trang này được dịch từ tiếng Anh; nếu hai bản khác nhau, bản tiếng Anh là bản đúng. ([English](../../troubleshooting.md))

Cách khắc phục những sự cố hay gặp nhất với aipager: bot không phản hồi, phiên không khởi động được hoặc không đăng nhập được, cập nhật bị lỗi, và các vấn đề với Mini App hay ngôn ngữ.

Các lỗi hay gặp và cách khắc phục. Khi không chắc, hãy chạy:

```sh
aipager doctor
```

Lệnh này chạy lần lượt mọi bước kiểm tra bên dưới và in ra gợi ý khắc phục chuẩn cho mỗi lỗi. Mã nguồn: `aipager/doctor.py`.

## <a id="another-aipager-daemon-already-owns-the-socket"></a>“Another aipager daemon already owns the socket”

Hai aipager không thể dùng chung một socket điều khiển. Lỗi này có nghĩa là một aipager vẫn đang chạy và trả lời trên socket đó (socket là `$XDG_RUNTIME_DIR/aipager.sock`, hoặc `/tmp/aipager.sock` khi không đặt `$XDG_RUNTIME_DIR`). Một file socket còn sót lại từ một aipager đã crash thì không sao: lần khởi động sau sẽ xóa nó và tạo socket mới. Trước tiên hãy dừng aipager đang chạy:

```sh
aipager service stop          # nếu nó chạy như dịch vụ
pkill -f 'aipager start'      # nếu không
```

Nếu bước kiểm tra socket bỏ sót, `aipager start` vẫn từ chối với `aipager is already running (pid=N)` và nêu tên file khóa của nó (`~/.local/share/aipager/daemon.lock`): hãy dừng tiến trình đó theo cùng cách.

## <a id="telegram-bot-doesnt-respond"></a>Bot Telegram không phản hồi

1. `aipager status`: nếu dòng aipager ghi `not running`, hãy khởi động nó.
2. `aipager doctor`: các bước kiểm tra `token_valid` và `chat_reachable` gọi API Telegram từ đầu tới cuối và cho thấy chính xác lỗi.
3. Sai chat: chạy `aipager config` và chọn **Test bot reachability**. Để sửa một chat riêng bị sai, thêm chat đúng bằng **Add a DM scope** (xem [cách tìm ID](groups.md#finding-ids-auto-detect)), rồi xóa chat sai trong **Edit a scope**.
4. Bot chưa bao giờ nhận `/start`: mở bot trong Telegram và chạm Start một lần.

## <a id="busy-cards-got-slower"></a>Thẻ làm việc chậm hơn

Telegram cho phép khoảng một tin nhắn mỗi giây vào một chat (và 20 tin mỗi phút vào một nhóm). Mỗi tin nhắn và mỗi lần sửa đều được tính. aipager cho mỗi chat một ngân sách riêng khoảng 1 lần gọi mỗi giây, có chút dư cho lúc dồn dập, và các thẻ làm việc của chat đó **dùng chung** ngân sách này. Dấu hiệu “đang nhập…” cũng nằm trong ngân sách đó, là thứ **ít quan trọng nhất** mà chat gửi đi (xem “Bong bóng đang nhập” bên dưới).

Phần của bong bóng được dành ra trước (một lần gọi mỗi 4,5 giây trong lúc việc đang chạy lâu nhất của chat còn chưa tới mười phút, thưa hơn khi việc đó kéo dài; xem “Bong bóng đang nhập”), và các thẻ chia nhau phần còn lại. Vì vậy một thẻ trong chat riêng được làm mới khoảng mỗi 4,8 giây; với hai phiên cùng làm việc trong một chat, mỗi thẻ khoảng mỗi 9,7 giây; với ba phiên, khoảng mỗi 14,5 giây. **Thẻ chậm hơn là ngân sách đang làm đúng việc của nó, không phải lỗi.** Câu trả lời, tin trả lời và phản hồi của nút bấm không bao giờ bị làm chậm để nhường chỗ cho thẻ: chúng luôn có một lượt dành riêng, còn một lần sửa thẻ không đủ lượt thì đơn giản là bị bỏ qua và thử lại ở vòng sau, thay vì xếp hàng trước câu trả lời của bạn.

Trong một **nhóm**, giới hạn là 20 lần gọi mỗi phút dù nhóm có bao nhiêu phiên, và riêng bong bóng đã dùng hết hai phần ba số đó. Các thẻ của nhóm cộng lại vẫn giữ một lần làm mới mỗi 10 giây (11 giây cho một thẻ), và bong bóng lấy phần còn lại: vì vậy trong nhóm, thỉnh thoảng bong bóng có thể biến mất một hai giây.

Để thẻ nhanh hơn: chạy ít phiên cùng lúc hơn trong mỗi chat, hoặc cho các phiên bận nhất một chat riêng (`aipager config`). Bạn cũng có thể chỉnh `STREAM_EDIT_INTERVAL` (mặc định `1.2`, nhịp khi thẻ đang chạy chữ) và `BUSY_EDIT_INTERVAL` (mặc định `3.0`, khi thẻ im ắng), dưới dạng biến môi trường của aipager (xem [cài đặt từ môi trường](commands.md#settings-in-the-environment)). Đặt một trong hai *thấp hơn* mức sàn của chat thì vô hại và không đổi gì: mức sàn thắng, và chính điều đó giữ chat dưới giới hạn của Telegram dù bạn đặt gì.

### <a id="a-long-turns-card-refreshes-less-often"></a>Thẻ của một việc kéo dài được làm mới thưa hơn

Nhịp ở trên áp dụng cho hai phút đầu của một việc. Sau đó thẻ **chậm dần khi việc kéo dài**, và từ phút thứ 10 đồng hồ của nó nhảy theo bước 30 giây, khớp với nhịp làm mới, nên nó không bao giờ trông như bị đứng:

| việc đã chạy | thẻ làm mới nhiều nhất mỗi | đồng hồ hiện |
|---|---|---|
| 0–2 phút | như ở trên (khoảng 4,8 giây cho một thẻ trong chat riêng) | `0:45` |
| 2–10 phút | 10 giây | `4:10` |
| 10–60 phút | 30 giây | `23:00`, `23:30` |
| hơn 60 phút | 30 giây | `1:23:00`, `1:23:30` |

Đồng hồ được làm tròn xuống theo bước 30 giây, và các lần làm mới cách nhau ít nhất 30 giây, đôi khi lâu hơn một chút. Vì vậy thỉnh thoảng thẻ nhảy cóc một bước: một lần làm mới lúc 23 phút 29 giây hiện `23:00`, và nếu lần tiếp theo đến lúc 24 phút 1 giây thì nó hiện `24:00`, nên `23:30` bị bỏ qua.

Một dòng công cụ mới hay một câu mới sẽ chờ lần làm mới tiếp theo; một **thay đổi trạng thái** (phiên chuyển từ đang làm việc sang chờ một agent chạy nền, và ngược lại) được hiện ngay, nhiều nhất một lần mỗi 10 giây. Các dòng agent đang chạy và dòng đang chờ dùng cùng các bước đó. Thẻ đã xong hiện thời lượng của việc theo đúng số giây (`23:17`).

Đây là điều ngăn một việc dài bốn tiếng sửa một tin nhắn hàng nghìn lần: ngày 2026-09-23 một thẻ đã làm đúng như vậy, và chat bị chặn bảy tiếng. Để giữ nhịp nhanh suốt cả việc, hãy tắt **`/settings` → ⏱ Cập nhật thẻ khi việc kéo dài** (cho cả chat, hoặc cho từng phiên từ Mini App hay `👤 Tùy chọn theo phiên`).

### <a id="the-typing-bubble"></a>Bong bóng đang nhập

Bong bóng “đang nhập…” được gửi bởi **một** vòng lặp cho mỗi chat, dù có bao nhiêu phiên đang làm việc trong đó (trong mọi ứng dụng Telegram, bong bóng là của cả chat), mỗi `TYPING_INDICATOR_INTERVAL` giây (mặc định 4,5: Telegram xóa trạng thái đang nhập sau 5 giây; `0` tắt bong bóng). Trong ngân sách của chat, nó được tính là thứ ít quan trọng nhất mà chat gửi đi:

- nó **chậm dần khi việc kéo dài**, theo thời gian của việc đang chạy lâu nhất trong chat: mỗi 4,5 giây trong mười phút đầu (bong bóng sáng liên tục), sau đó mỗi 15 giây; Telegram hiện nó trong 5 giây, nên bong bóng của một việc đã lâu sẽ nhấp nháy thay vì sáng liên tục. Ở mức 4,5 giây, riêng nó đã là 800 lần gọi mỗi giờ và giới hạn mỗi giờ (bên dưới) sẽ tắt nó trong những khoảng dài; tắt **⏱ Cập nhật thẻ khi việc kéo dài** sẽ giữ nó ở 4,5 giây;
- nó **hiện ngay từ đầu mỗi việc**; một thẻ còn mới được làm mới chậm hơn một chút để nhường chỗ: phần của bong bóng được dành ra trước khi các thẻ chia nhau phần còn lại (ở trên), nên cả hai cộng lại không bao giờ vượt giới hạn của chat;
- nó không bao giờ lấy lượt mà một lần sửa thẻ cần: một bong bóng đến hạn ngay sau một lần sửa thẻ sẽ chờ nửa giây (`TYPING_RETRY_WAKE`) rồi thử lại, nên nó trễ nhiều nhất một hai giây, không bao giờ bị mất;
- nó là thứ đầu tiên bị bỏ khi lượng gửi mỗi giờ của chat lên cao (bên dưới);
- một lỗi 429 trên chính bong bóng chỉ chặn bong bóng, trong đúng khoảng thời gian Telegram yêu cầu (các thẻ vẫn tiếp tục), nhưng nó bắt đầu giai đoạn cảnh báo sáu tiếng của chat (tốc độ bị giới hạn ở 0,5 lần gọi/giây, nên các thẻ cũng chậm lại);
- một **lệnh chặn** trên bong bóng (`retry_after` vượt quá ngưỡng bên dưới) tắt việc gửi vào chat y như lệnh chặn trên bất kỳ lần gọi nào khác: không có gì được gửi vào đó nữa, và câu trả lời của việc được giữ lại rồi gửi khi lệnh chặn hết.

Trước đây bong bóng này miễn phí (một vòng lặp cho mỗi phiên đang làm việc, nằm ngoài mọi ngân sách), cho tới ngày 2026-09-23 hai phiên trong một chat riêng đã gửi nó khoảng 5.400 lần trong ba tiếng và Telegram giới hạn tốc độ chính bong bóng.

## <a id="the-bot-slowed-down-a-rate-limit-429"></a>Bot chậm lại: giới hạn tốc độ (429)

Nếu Telegram vẫn giới hạn tốc độ một chat, nó trả lời một lần gọi bằng `429` kèm `retry_after` vài giây. aipager ngừng gọi vào chat đó đúng chừng ấy thời gian, sau đó gửi lại một lần đã bị hoãn, và **nhân đôi khoảng cách làm mới thẻ của chat đó** (tối đa ×8). Mỗi phút im ắng lại chia đôi nó cho tới khi về bình thường.

Bạn sẽ thấy:

- `aipager status` (và dòng `aipager daemon` của `aipager doctor`) hiện **`Telegram flood backoff ×4 (chat …), last 429 12 s ago`**.
- Đúng một dòng trong `aipager logs`, không có traceback: `flood: chat … 429 retry_after=5s → cadence ×2`.
- Không có gì bị tắt, và **không câu trả lời nào bị mất**: nó được hoãn lại, không bị bỏ.
- **Tốc độ gửi mà chat đã giành được giảm một nửa**, và chat bước vào **giai đoạn cảnh báo sáu tiếng** (`FLOOD_WARNING_HOURS`): tốc độ của nó không được vượt quá 0,5 lần gọi/giây (`FLOOD_WARNED_CEILING`), và nó tăng trở lại chậm. `aipager status` cho thấy điều đó: `Telegram chat 123: rate 0.25/s (ceiling 0.50/s), 212/1200 calls in the last hour (as of 18s ago), 7/30 in the last minute - warning regime, 5h 52m left`.

Bạn không cần làm gì. Nó tự hết. Dòng gửi chậm biến mất khi chat đã im ắng một hai phút; tốc độ tăng lại 0,1 lần gọi/giây sau mỗi khoảng im ắng (bình thường là một phút, trong giai đoạn cảnh báo là 36 phút), và mức trần đầy đủ trở lại khi giai đoạn đó kết thúc. Trong suốt thời gian đó `aipager doctor` vẫn giữ dòng aipager màu xanh: một chat đang gửi chậm lại là hoạt động bình thường. (Trước đây một lỗi 429 được bỏ qua sau khoảng năm phút. Lời cảnh báo duy nhất của Telegram trước lệnh chặn ngày 2026-09-23 đến sớm hơn 3 giờ 23 phút, và chỉ vài phút sau lời cảnh báo đó chat đã quay lại tốc độ tối đa.)

### <a id="the-hourly-budget"></a>Ngân sách mỗi giờ

Mỗi chat còn có một **giờ** trượt: tối đa `FLOOD_HOURLY_MAX` (1200) lần gọi trong bất kỳ 60 phút nào, tính chung bong bóng đang nhập, lần sửa thẻ và câu trả lời; chỉ có reaction là được miễn. 120 lần cuối (`FLOOD_HOURLY_ESSENTIAL_RESERVE`) được dành cho câu trả lời, tin trả lời và yêu cầu:

- ở mức 810 lần gọi trong giờ, bong bóng đang nhập tạm dừng (nó quay lại khi xuống dưới 648);
- ở mức 1080, chat bước vào **chế độ tối thiểu** (bên dưới) cho tới khi giờ đó giảm về 864;
- câu trả lời không bao giờ bị từ chối vì giới hạn mỗi giờ; nếu chúng có lúc vượt quá 1200, log sẽ ghi lại điều đó mỗi giờ một lần.

`aipager status` hiện số lần gọi của chat trong giờ vừa qua so với ngân sách của nó. Con số lấy từ file trạng thái mà aipager ghi lại nhiều nhất mỗi phút một lần trong lúc có lần gọi, nên nó được ghi kèm độ cũ. Hai phiên bận rộn gửi vào một chat riêng hàng giờ liền vẫn nằm xa dưới ngân sách (sự cố ngày 2026-09-23, khi chạy lại: khoảng 900 lần gọi trong giờ bận nhất, so với khoảng 3.400 theo mô phỏng cho cùng khối lượng việc khi không có ngân sách).

### <a id="the-earned-rate-and-why-your-cards-may-be-slower-than-they-were"></a>Tốc độ giành được, và vì sao thẻ của bạn có thể chậm hơn trước

Từ bản 0.7.13, tốc độ gửi ổn định của mỗi chat **được học ra chứ không phải đoán trước**. Telegram không công bố giới hạn thực sự áp dụng cho bot của bạn (nó phụ thuộc vào lịch sử gần đây của tài khoản bạn), nên aipager cho mỗi chat bắt đầu ở 0,5 lần gọi/giây, cộng 0,1 cho mỗi phút im ắng tới mức trần 1/giây, chia đôi khi gặp 429 và hạ xuống 0,05 sau một lệnh chặn. Vì vậy một bot vừa bị chặn sẽ gửi cẩn thận hơn nhiều so với một bot chưa từng bị, và nó giành lại tốc độ trong những giờ sau đó.

Nếu tốc độ của một chat xuống dưới 0,2 lần gọi/giây, hoặc phần ngân sách mỗi giờ dành cho thẻ và bong bóng đã dùng hết, chat bước vào **chế độ tối thiểu**: thẻ làm việc ngừng chuyển động và chỉ hiện một dòng tĩnh `⏳ x1 · đang làm việc (thẻ tạm thời không cập nhật)`, bong bóng đang nhập dừng, và thanh trạng thái được ghim hiện `⏸ thẻ tạm thời không cập nhật (giới hạn mỗi giờ của Telegram)` (hoặc `(giới hạn của Telegram)` khi chính tốc độ là thứ đưa chat vào đó), ngoài ra không thay đổi gì cho tới khi chế độ này kết thúc. **Câu trả lời, tin trả lời và yêu cầu cấp quyền vẫn tiếp tục được gửi**: đó chính là mục đích. Thẻ chiếm khoảng 95% những gì bot này gửi và câu trả lời khoảng 5%, nên khi bị ép, nó bỏ bớt phần hình ảnh chứ không bỏ công việc. `aipager doctor` báo chế độ tối thiểu như một cảnh báo để một thẻ đang tạm dừng không bao giờ bị nhầm là thẻ hỏng; nó tự kết thúc khi tốc độ hồi phục.

## <a id="the-bot-went-quiet-flood-control"></a>Bot im lặng: Telegram chặn gửi (flood control)

Một `retry_after` vượt quá `TELEGRAM_MAX_RETRY_AFTER` (mặc định 90 giây) không phải giới hạn tốc độ mà là một **lệnh chặn**, và nó có thể kéo dài hàng giờ. Nhìn từ chat thì trông như bot đã chết: tin nhắn vẫn tới Claude, các phiên vẫn làm việc, nhưng không có câu trả lời nào quay về.

Bạn sẽ thấy:

- `aipager status` (và dòng `aipager daemon` của `aipager doctor`) hiện **`Telegram flood-muted until HH:MM (chat …)`**.
- Một dòng trong `aipager logs`: `Telegram flood control — chat … muted for Ns (until HH:MM) …`, rồi im lặng với chat đó. Sau đó là một dòng `flood mute on chat … lifted`.
- `aipager status` còn hiện đầy đủ trạng thái của chat: `Telegram chat 123: rate 0.05/s (ceiling 0.50/s), 431/600 calls in the last hour (as of 12s ago) - MINIMAL MODE, card updates paused - flood-muted until 09:41 - warning regime, 5h 59m left (1 ban(s) in the last 7 days)`.

aipager tắt việc gửi vào chat đúng khoảng thời gian Telegram yêu cầu và **không gọi bất kỳ lần nào, dưới bất kỳ hình thức nào** vào đó: không câu trả lời, không sửa thẻ làm việc, không file đính kèm, không reaction, không dấu hiệu đang nhập, không thông báo nhanh sau khi chạm nút, và không cả các câu trả lời mà lệnh của bạn lẽ ra tạo ra. Mỗi thứ như vậy sẽ là một vi phạm mới làm lệnh chặn kéo dài thêm; ngày 2026-09-15, một yêu cầu gửi vào giữa một lệnh chặn đang có hiệu lực đã biến lệnh chặn 21 phút thành 9,5 tiếng. Vì vậy một lệnh gõ trong lúc bị tắt gửi sẽ không nhận được trả lời nào cả, và **một lần chạm nút cũng không được xác nhận**: cho tới bản 0.7.12 thông báo nhanh vẫn được gửi, với giả định rằng Telegram tính nó riêng. Về nhịp gửi thì đúng là vậy; về lệnh chặn thì không. Các chat khác không bị ảnh hưởng.

**Nhắn cho bot trong lúc bị chặn là an toàn, và không có gì bị mất.** Không có gì bạn làm trong chat khiến bot gọi Telegram trong lúc chat bị tắt gửi, nên nó không thể làm lệnh chặn kéo dài thêm:

- Một tin nhắn bạn gửi (chữ, tin nhắn thoại, file, mẫu nhanh) vẫn tới Claude và phiên vẫn làm việc với nó. Thẻ làm việc của nó được giữ lại, không bị bỏ: nếu việc vẫn đang chạy khi lệnh chặn hết, thẻ sẽ hiện ra lúc đó. Sau một lệnh chặn, chat còn ở chế độ tối thiểu một thời gian, nên thẻ có thể đến muộn hơn lúc hết chặn vài phút. Nếu việc đã xong trong lúc bị chặn, bạn nhận được câu trả lời và không có thẻ.
- **🔄 Thử lại** không làm gì trong lúc bị chặn. Tin nhắn không được gửi lại và nút vẫn còn, nên bạn có thể chạm lại sau khi hết chặn. Cho tới bản 0.7.14, tin nhắn vẫn đi tới Claude trong khi thông báo lỗi và nút của nó vẫn còn, nên chạm lần hai sẽ gửi nó thêm lần nữa.
- Bàn phím chính cũng được giữ lại, kể cả bàn phím mà một lần khởi động lại gửi đi (ở bản 0.7.14 trở về trước, nó bị mất cho tới khi có gì khác làm mới nó). Nó được gửi sau khi hết chặn.

Sau khi hết chặn, mọi thứ đến theo thứ tự này: các câu trả lời bị giữ, rồi thẻ của các việc vẫn đang chạy, rồi bàn phím. Một thẻ phải chờ chế độ tối thiểu kết thúc thì đến sau bàn phím.

**Câu trả lời không bị mất.** Một câu trả lời xong trong lúc chat bị tắt gửi sẽ được giữ lại và gửi đi trong vòng vài giây sau khi hết chặn, với dòng đầu tiên là `⏳ đến muộn: bị giữ 42 phút vì giới hạn của Telegram`. Bạn không cần hỏi lại, và nếu đã hỏi lại thì cả hai câu trả lời đều đến, cái cũ trước: một lệnh chặn kéo dài hàng giờ trải qua nhiều việc và câu trả lời của mỗi việc đều là của bạn. (Câu trả lời bị giữ nằm trong bộ nhớ: nếu bạn khởi động lại aipager trong lúc còn câu trả lời đang chờ, chúng sẽ mất; log lúc tắt ghi rõ bao nhiêu. Một chat giữ tối đa 20 câu trả lời, và không giữ gì cũ hơn 24 giờ; mọi thứ bị bỏ vì một trong hai lý do đó đều có một cảnh báo trong log nêu rõ đó là gì.)

**Một lệnh chặn làm chat chậm hơn sau đó, chứ không nhanh hơn.** Ngay khi lệnh chặn được ghi nhận, tốc độ học được của chat rơi xuống mức sàn và lệnh chặn được đếm; những giờ bị tắt gửi không giành lại được gì, việc tăng tốc bắt đầu lại từ lúc hết chặn, và trong **bảy ngày** (`FLOOD_BAN_MEMORY_DAYS`) mức trần tốc độ *và* ngân sách mỗi giờ của chat đều bị chia cho một cộng số lệnh chặn trong tuần đó: một lệnh chặn chia đôi cả hai, hai lệnh chặn chia ba. `aipager status` hiện tất cả những điều này. (Trước đây trí nhớ này chỉ là 24 giờ và chỉ chia đôi mức trần; một chat bị chặn ngày 2026-09-19 đã quay lại tốc độ tối đa và bị chặn bảy tiếng vào ngày 2026-09-23.) Năm lệnh chặn trở lên trong một tuần sẽ giữ chat ở chế độ tối thiểu cho tới khi chúng hết hạn: câu trả lời vẫn được gửi, thẻ vẫn tạm dừng.

Những điều KHÔNG nên làm:

- Đừng khởi động lại aipager để “sửa” nó. Lệnh tắt gửi tự hết vào thời điểm đã hiện. Từ bản 0.7.13, khởi động lại không còn quên lệnh chặn nữa (thời hạn, tốc độ giành được của chat và lịch sử lệnh chặn được lưu vào `~/.claude/aipager-flood-state.json` và được khôi phục khi khởi động, số lần gọi trong giờ vừa qua và giai đoạn cảnh báo của chat cũng vậy), nên khởi động lại cũng không còn làm nó kéo dài thêm. Nhưng nó sẽ vứt bỏ mọi câu trả lời còn đang bị giữ, và chẳng sửa được gì.
- Đừng hạ `TELEGRAM_MAX_RETRY_AFTER` xuống dưới mức mặc định 90 giây với hy vọng được thử lại sớm hơn: mọi thứ vượt qua ngưỡng đó là lệnh chặn, không phải giới hạn tốc độ.

Để tránh nó: chạy ít phiên cùng lúc hơn trong mỗi chat, hoặc cho các phiên bận nhất một chat riêng (`aipager config`).

## <a id="a-session-dropped-off-the-pinned-status-bar-it-is-gone"></a>Một phiên biến khỏi thanh trạng thái được ghim (nó đã GONE)

Tiến trình dtach của phiên đó đã thoát (máy tính khởi động lại, `pkill claude`, ai đó gõ `exit` trong phiên dtach đang kết nối). Hãy tạo lại phiên: cuộc trò chuyện vẫn còn trong thư mục `~/.claude/projects/...` của nó.

Cách dễ nhất là `/resume <label>` trong Telegram (hoặc chỉ `/resume` để chọn từ danh sách): nó khởi động lại phiên và tiếp tục cuộc trò chuyện. Từ dòng lệnh:

```sh
aipager resume <label>             # giống vậy, từ terminal
aipager session <label>            # hoặc một phiên mới, không có lịch sử
aipager session <label> --continue # dtach mới, cuộc trò chuyện gần nhất của thư mục
```

Thông báo trong chat cho biết vì sao phiên kết thúc, dựa trên mã thoát mà `claude` để lại (aipager ghi nó vào `claude-exit-<session>.json` khi `claude` thoát):

- `🔴 x1 · Phiên bị crash hoặc đã bị tắt`: không có mã thoát nào được ghi (máy tính đã khởi động lại, hoặc tiến trình của phiên bị tắt cùng lúc).
- `🔴 x1 · Phiên đã đóng`: `claude` kết thúc bình thường (mã thoát 0).
- `🔴 x1 · Phiên đã thoát với mã lỗi 2`: `claude` thất bại với mã đó.
- `🔴 x1 · Phiên bị tắt bởi tín hiệu SIGKILL`: có thứ gì đó đã tắt `claude` (mã thoát trên 128 cho biết tín hiệu).
- `🔴 x1 · Claude Code đã dừng ngay sau khi khởi động (mã thoát 1)`: `claude` bỏ cuộc trong vòng 10 giây sau khi khởi động, thường là do đối số hoặc cài đặt của chính nó. Kết nối bằng `aipager session x1` để xem thông báo của nó, hoặc tự khởi động nó trong một terminal.
- `🔴 x1 · Claude Code đã dừng ngay sau khi khởi động vì cuộc trò chuyện của nó đang chạy ở chế độ chạy nền của Claude Code`: Claude Code từ chối tiếp tục một cuộc trò chuyện mà một tác vụ chạy nền vẫn đang giữ. Chạm `↩️ Đưa về ngay`: aipager dừng tác vụ đó nếu nó đang không làm gì (nếu đang làm việc thì hỏi trước) và tiếp tục cuộc trò chuyện ở đây. Xem phần tiếp theo.

## <a id="a-session-moved-to-claude-codes-background"></a>Một phiên đã chuyển sang chế độ chạy nền của Claude Code

`🌙 x1 đã chuyển sang chế độ chạy nền của Claude Code, và tin nhắn tiếp theo của bạn sẽ đưa phiên này về lại đây.`

Nhấn ← khi ô nhập của Claude Code trống sẽ chuyển cuộc trò chuyện của phiên sang một tác vụ chạy nền của Claude Code, và terminal hiện chế độ xem agent của Claude Code thay cho cuộc trò chuyện. aipager nhận ra trong vài giây và thôi gõ vào terminal đó: bất cứ thứ gì gõ vào đó bây giờ đều có thể khởi động một tác vụ chạy nền khác. Tác vụ vẫn tiếp tục làm việc, và thẻ, câu trả lời và các yêu cầu cấp quyền của nó vẫn tới chat như của phiên. Trong Mini App, phiên hiện “đang chạy nền”, hoặc “đang chờ bạn” khi tác vụ của nó đang chờ một yêu cầu cấp quyền mà bạn có thể trả lời từ chat.

Để đưa nó về lại:

- Gửi cho nó một tin nhắn. Tin nhắn chờ (👀), aipager dừng tác vụ chạy nền (`claude stop <job>`), khởi động lại phiên trên cuộc trò chuyện của tác vụ với cài đặt riêng của aipager, rồi gửi tin nhắn. Nếu tác vụ vẫn đang làm việc, hoặc việc đã chuyển đi cùng ← vẫn đang chạy, bạn được hỏi trước: `Dừng và đưa về` dừng việc nó đang làm, `Cứ để vậy` để nó làm xong (đưa phiên về lại sau). Trong vài giây đầu sau ←, một tác vụ chạy nền mới có thể trông như đang không làm gì ngay trước khi nó tiếp tục việc đó, nên một tin nhắn gửi vào lúc ấy sẽ chờ một chút trước khi aipager quyết định. Người có vai trò không được khởi động lại phiên sẽ nhận `Tin nhắn bạn gửi x1 sẽ chờ đến khi có người đưa phiên này về lại từ chế độ chạy nền của Claude Code.`
- Hoặc chạm `↩️ Đưa về ngay` dưới thông báo, gửi `/restart x1`, hoặc chạm “Đưa về” trong Mini App. `/stop` khi tác vụ đang làm việc sẽ dừng việc đó và đưa phiên về lại. Một nút còn lại từ lần chuyển sang chạy nền trước sẽ trả lời `x1 không ở trong chế độ chạy nền của Claude Code.` và không làm gì. Khi một lần đổi chế độ phải khởi động lại phiên (chuyển sang Chế độ Toàn quyền hoặc rời Chế độ Toàn quyền) rơi vào lúc tác vụ đang làm việc, `Dừng và đưa về` sẽ đưa phiên về lại ở chế độ bạn đã chọn.

Khi một quy tắc an toàn dừng việc của phiên trong lúc phiên đang ở chế độ chạy nền, aipager dừng tác vụ chạy nền. Nếu không dừng được, thông báo dừng sẽ nói rằng việc bị chặn có thể vẫn đang chạy ở đó, và dòng đầu của thông báo không kết thúc bằng `(đã dừng)`; hãy dừng tác vụ bằng `claude stop <job>` trong một terminal.

Cho tới lúc đó, các lệnh sẽ gõ vào phiên (`/compact`, `/model`, việc đổi sang Chế độ Hỏi hoặc Chế độ Auto, `/now`, “Thử lại”) trả lời `Đưa x1 về lại từ chế độ chạy nền của Claude Code trước.`, và một câu trả lời cho yêu cầu mà aipager sẽ phải gõ nhận `Để trả lời, đưa x1 về lại từ chế độ chạy nền của Claude Code trước.` Các câu trả lời đi qua hook (phần lớn yêu cầu cấp quyền) vẫn hoạt động.

`/resume`, “Tiếp tục” trong Mini App và `aipager resume` cũng đi theo một cuộc trò chuyện đã chuyển đi theo cùng cách: cuộc trò chuyện mới nhất được tiếp tục, và một tác vụ chạy nền vẫn giữ nó sẽ bị dừng trước nếu đang không làm gì. `aipager session x1 --resume <id>` làm điều tương tự trong terminal; khi tác vụ đang làm việc, nó in `claude stop <job>` và `claude attach <job>` rồi thoát với mã 1 thay vì khởi động bất cứ thứ gì.

## <a id="claude-code-asks-whether-to-resume-a-conversation"></a>Claude Code hỏi có tiếp tục một cuộc trò chuyện không

`❓ x1: Claude Code hỏi có tiếp tục cuộc trò chuyện này không. Cuộc trò chuyện đã lâu không được dùng, và tiếp tục nó sẽ dùng một phần giới hạn sử dụng 5 giờ của bạn.`

Đôi khi Claude Code đặt một câu hỏi trong terminal của chính nó trước khi tiếp tục một cuộc trò chuyện dài, và không báo cho hook nào: `Resume this conversation?` khi một cuộc trò chuyện lớn đã lâu không được dùng (tiếp tục nó sẽ dùng một phần giới hạn sử dụng 5 giờ của bạn), `Resume from summary` khi một cuộc trò chuyện cũ và lớn được mở lại, và vài câu khác. aipager đọc bản ghi phiên do chính Claude Code lưu, nên biết khi có câu hỏi như vậy đang mở. Trong lúc câu hỏi còn mở, aipager không gõ gì vào terminal đó: tin nhắn bạn gửi sẽ chờ (👀) và được gửi đến Claude ngay khi câu hỏi được trả lời.

- **Ngay sau khi khởi động lại, đổi chế độ, đưa về hoặc tiếp tục một phiên**, aipager không thể biết Claude Code đang hiện câu hỏi nào trong số này, nên thẻ ghi `❓ x1: Claude Code đang đặt một câu hỏi trong terminal trước khi tiếp tục cuộc trò chuyện này.` và chỉ có một nút, `Tiếp tục cuộc trò chuyện này`. Nút này trả lời câu hỏi giống như nhấn Escape ở đó: cuộc trò chuyện tiếp tục nguyên như cũ, với toàn bộ lịch sử. Để bắt đầu lại hoặc thu gọn cuộc trò chuyện, hãy chạm nút đó rồi gửi `/clear` hoặc `/compact`.
- **Với một phiên đã sẵn sàng mà lâu không được dùng**, Claude Code tự hỏi (với gói đăng ký, khoảng một giờ sau câu trả lời cuối). Lúc đó không có gì hiện ra; khi bạn gửi tin nhắn, tin nhắn sẽ chờ và thẻ ở trên xuất hiện với `Tiếp tục` và `Bắt đầu cuộc trò chuyện mới`. Tiếp tục tiếp tục cuộc trò chuyện. Bắt đầu cuộc trò chuyện mới rời khỏi nó và bắt đầu một cuộc trò chuyện trống (aipager gõ `/clear`), và tin nhắn đang chờ của bạn là tin nhắn đầu tiên của cuộc trò chuyện mới. Khác với tùy chọn của chính Claude Code, cuộc trò chuyện mới không trỏ đến cuộc cũ. Bạn cần có quyền gửi `/clear` trong chat đó.
- **Mọi câu hỏi hoặc bảng khác** mà Claude Code hiện trong terminal của nó (ví dụ một `/config` gửi từ Telegram) sẽ có một ghi chú, không có nút: `❓ x1 đang chờ trả lời một câu hỏi trong terminal của phiên. Hãy trả lời ở đó, rồi các tin nhắn gửi trong lúc chờ sẽ đến Claude ngay sau đó.`

Bạn luôn có thể trả lời trong terminal; khi đó thẻ ghi `x1: câu hỏi đã được trả lời trong terminal.` Một nút được chạm sau khi câu hỏi đã đóng sẽ không làm gì và trả lời `Câu hỏi này không còn mở nữa.` aipager không bao giờ đưa ra `Don't ask me again`: tùy chọn đó thay đổi cài đặt của chính Claude Code cho mọi phiên.

## <a id="a-permission-prompt-with-no-news-for-5-minutes"></a>Một yêu cầu cấp quyền không có tin gì trong 5 phút

Nếu một phiên đang chờ một yêu cầu cấp quyền hay câu hỏi và Claude Code không báo gì trong 5 phút, aipager đọc cuộc trò chuyện đã lưu của phiên. Chỉ tin từ chính Claude và từ agent đã hỏi được tính: một agent chạy nền vẫn tiếp tục làm việc không cản việc kiểm tra này. Chỉ khi nó cho thấy yêu cầu đã xong (đã trả lời trong terminal, và tin đó bị mất) thì aipager mới thôi chờ và coi phiên là đang làm việc trở lại. Nếu không, yêu cầu vẫn mở dù mất bao lâu: thẻ và thanh được ghim vẫn báo phiên cần bạn trả lời, không có ghi chú “vẫn đang làm việc” nào được gửi, và tin nhắn của bạn được giữ lại cho đến khi bạn trả lời (xem [chữ](commands.md#text)). Claude Code thoát khi yêu cầu còn mở thì phiên kết thúc. Các nút của yêu cầu vẫn trả lời hộp thoại nếu nó vẫn đang mở (xem [câu trả lời khi việc kết thúc](commands.md#idle-responses)).

Để đổi thời gian chờ:

```sh
AIPAGER_INTERACTIVE_TIMEOUT=300 aipager start    # tính bằng giây
```

## <a id="voice-extra-wont-install-via-telegram"></a>Không cài được tính năng thoại qua Telegram

Nút `[📦 Cài tính năng thoại]` chạy trình cài đặt và sửa tin nhắn của nó vài giây một lần trong lúc cài (`vẫn đang chạy… (25 giây)`). Nếu việc cài thất bại, tin nhắn hiện mã thoát và 500 ký tự cuối trong đầu ra của trình cài đặt. Các nguyên nhân thường gặp:

- Mạng: pip không kết nối được tới PyPI. Kiểm tra kết nối từ máy tính đang chạy aipager.
- Ổ đĩa: `~/.cache/huggingface/` cần khoảng 74 MB cho mô hình và bộ nhớ đệm wheel của pip cần thêm khoảng 250 MB. Hãy giải phóng dung lượng trước.
- Permission denied: venv chỉ đọc. Chuyển sang `uv tool install`, cách này luôn dùng một venv thuộc về người dùng của bạn.

Nếu bot mất kết nối giữa lúc cài, bản thân việc cài trên máy thường đã xong: hãy khởi động lại aipager và thử lại một tin nhắn thoại.

## <a id="the-mini-app-link-isnt-working"></a>Link Mini App không hoạt động

Khi không tạo được link Mini App, `/app` cho biết lý do. Người có thể sửa máy tính (chủ bot khi cài cho riêng mình, quản trị viên của chat đó trong nhóm) nhận được nguyên nhân và cách xử lý; những người khác nhận được `📱 Mini App hiện không dùng được. Hãy gửi lại /app sau.` `aipager doctor` cũng nói như vậy ở dòng `miniapp` (là cảnh báo, không bao giờ là lỗi), kèm số lần thử thất bại và khi nào thử lần tới.

aipager vẫn tiếp tục tự thử lại: đầu tiên vài lần thử nhanh, sau đó cứ 10 phút một lần (`TUNNEL_RETRY_SLOW_SECONDS`, không bao giờ dưới 60 giây), và một lệnh `/app` trong giai đoạn chậm này bắt đầu ngay một lần thử (tối đa mỗi phút một lần). Khi máy tính được sửa, Mini App quay lại mà không cần khởi động lại.

### <a id="the-dns-server-gave-an-incomplete-answer"></a>Máy chủ DNS trả lời thiếu

`/app` báo `máy chủ DNS của máy tính này trả lời thiếu`. Máy chủ DNS chỉ trả lời một phần danh sách khi cloudflared tìm các máy chủ của Cloudflare (một vùng, trong khi Cloudflare công bố hai), và khi đó cloudflared dừng lại. Lỗi nằm ở máy chủ DNS mà máy tính được cấp (thường là của router hoặc của mạng máy ảo), không phải ở aipager. Hãy kiểm tra:

```
resolvectl query -t SRV _v2-origintunneld._tcp.argotunnel.com
```

Kết quả phải có hai bản ghi. Nếu chỉ có một, hãy đặt máy tính dùng máy chủ DNS khác, ví dụ 1.1.1.1. Với netplan (Ubuntu), giữ địa chỉ mà DHCP cấp nhưng bỏ máy chủ DNS của nó, trong tệp của bạn ở `/etc/netplan/` (`eth0` là tên giao diện mạng của bạn):

```yaml
network:
  ethernets:
    eth0:
      dhcp4: true
      dhcp4-overrides:
        use-dns: false
      nameservers:
        addresses: [1.1.1.1, 1.0.0.1]
```

Sau đó chạy `sudo netplan apply`. Nếu chỉ dùng systemd-resolved, hãy tạo một tệp như `/etc/systemd/resolved.conf.d/dns.conf`:

```ini
[Resolve]
DNS=1.1.1.1 1.0.0.1
Domains=~.
```

Sau đó chạy `sudo systemctl restart systemd-resolved`. Kiểm tra lại bằng `resolvectl`: khi đã có hai bản ghi, lần thử tiếp theo của aipager sẽ đưa Mini App trở lại.

### <a id="what-the-other-answers-mean"></a>Ý nghĩa của các thông báo khác

- `máy tính này không tìm được các máy chủ của Cloudflare qua DNS`: việc tìm kiếm thất bại hoàn toàn (không có trả lời, hoặc hết thời gian chờ). Hãy kiểm tra kết nối internet và máy chủ DNS của máy tính như ở trên.
- `cloudflared không lấy được link từ Cloudflare`: cloudflared không kết nối được tới `api.trycloudflare.com` để xin link. Hãy kiểm tra xem máy tính có mở được https://api.trycloudflare.com không (tường lửa có thể chặn).
- `máy tính này không kết nối được tới các máy chủ của Cloudflare qua cổng 7844 (UDP)`: cloudflared kết nối tới Cloudflare qua cổng UDP 7844, và có thứ gì đó đang chặn. Hãy cho phép UDP 7844 đi ra trong tường lửa hoặc mạng của máy tính.
- `aipager không tải hoặc chạy được cloudflared`: lần đầu, aipager tải một bản cloudflared đã được kiểm tra; việc tải, kiểm tra hoặc chạy đã thất bại. Hãy kiểm tra kết nối internet; `aipager logs` cho biết bước nào thất bại.
- `cloudflared đang chạy nhưng link của nó chưa bao giờ trả lời từ internet`: cloudflared có link, nhưng không có gì tới được aipager qua link đó. aipager dừng tunnel đó và mở một tunnel mới.
- `Mini App hiện không hoạt động`: một nguyên nhân mà aipager không nhận ra. `aipager logs` hiện thông báo của chính cloudflared, và các tệp của nó là `~/.claude/aipager-cloudflared.log` và `~/.claude/aipager-cloudflared.err`.

Thông báo của chính cloudflared chỉ ghi vào log của aipager, không bao giờ vào chat. Khi đã đặt `MINIAPP_PUBLIC_URL`, aipager không mở tunnel nào và những điều trên không áp dụng. Trong lúc tunnel không hoạt động trên một máy tính cũng có Tailscale, `/app` đưa ra địa chỉ Tailscale.

## <a id="open-app-shows-open-this-page-from-the-telegram-app-to-sign-in"></a>Mở Mini App thì thấy “Hãy mở trang này từ ứng dụng Telegram để đăng nhập.”

Trang đã tải, nhưng script Mini App SDK của Telegram (script tạo ra `initData`) thì không, nên trang không có gì để đăng nhập và không gọi API nào cả. Câu thông báo nghe như lỗi của bạn; thực ra nguyên nhân là ở mạng.

Các phiên bản aipager gần đây tự tải script đó và phục vụ nó từ chính nguồn của trang (`/telegram-web-app.js`), nên điện thoại chỉ cần kết nối được tới máy chủ đã gửi trang, không cần cả `telegram.org`. Nếu bạn thấy lỗi này trên một bản cũ, hãy nâng cấp.

Sau đó, theo thứ tự:

1. Xem mã nguồn của trang. Nếu thẻ `<script>` của nó trỏ tới `https://telegram.org/js/telegram-web-app.js`, aipager vẫn chưa tải được script và trang đang tạm tải nó từ Telegram, mà đó chính là trường hợp hỏng trên điện thoại không kết nối được tới `telegram.org`. aipager tải script khi máy chủ Mini App khởi động và thử lại nhiều nhất mỗi ngày một lần, nên khởi động lại aipager sẽ thử lại ngay; `journalctl --user -u aipager | grep "webapp sdk"` cho biết điều gì đã sai (thường là `telegram.org` bị chặn hoặc bị lọc).
2. Nếu thẻ trỏ tới `/telegram-web-app.js`, hãy kiểm tra rằng aipager phục vụ nó: `curl -sI http://127.0.0.1:8765/telegram-web-app.js` trên máy tính chạy aipager (đổi cổng nếu bạn đã đổi) phải trả lời `200` với `Content-Type: application/javascript`. Bản sao nằm trong `~/.local/share/aipager/webapp-sdk/`.
3. Bạn đã mở URL trong một trình duyệt thường chứ không phải từ nút `/app` hay nút menu của bot: khi đó thông báo này là đúng. SDK chỉ tạo ra `initData` bên trong Telegram.
4. Trang đã mở quá năm phút: `initData` hết hạn và trang yêu cầu được mở lại. Chạm `/app` lần nữa.
5. Bạn đã chạm `📱 App` trên bàn phím từ một phiên bản aipager cũ hơn. Telegram không cấp `initData` cho Mini App được mở từ một nút bàn phím, nên bàn phím của aipager không còn nút đó nữa. Gửi `/start` để nhận bàn phím hiện tại, rồi mở Mini App bằng nút menu hoặc `/app`.

## <a id="pyexpat-_xml_setalloctrackeractivationthreshold-on-brew-install"></a>`pyexpat _XML_SetAllocTrackerActivationThreshold` khi cài bằng brew

Gói `python@3.12` của Homebrew được build với một libexpat mới hơn bản có trong hệ thống của bạn, gần như luôn vì **Xcode và Command Line Tools đã lỗi thời** trên macOS Tahoe (26.x). Đầu ra của brew thường cũng nói vậy. Hai cách sửa:

- **Dùng `uv tool install aipager`** thay thế. uv mang theo python riêng, tránh được hoàn toàn vấn đề này. Đây là cách được khuyên dùng trên macOS; xem [README](README.md#install).
- **Cập nhật Xcode và Command Line Tools**:
  ```sh
  sudo rm -rf /Library/Developer/CommandLineTools
  sudo xcode-select --install
  ```
  Hoặc mở Xcode trong App Store và cập nhật lên bản mới nhất.

## <a id="modulenotfounderror-aipager"></a>“ModuleNotFoundError: aipager”

Chương trình aipager của bạn trỏ tới một Python không còn cài aipager nữa (thường sau khi xóa venv). Hãy cài lại:

```sh
uv tool install --reinstall aipager
# hoặc trình cài đặt bạn đã dùng từ đầu: pipx, brew, pip
```

## <a id="the-session-list-was-lost-or-damaged"></a>Danh sách phiên bị mất hoặc bị hỏng

aipager giữ các phiên của nó trong `~/.claude/aipager-sessions.json`, ghi lại một cách nguyên tử (một file mới, rồi đổi tên), nên một lần ghi bị ngắt giữa chừng vẫn để file cũ nguyên vẹn. Nếu dù vậy file không có, không đọc được hoặc không phải JSON hợp lệ, aipager ghi vào log rằng nó bắt đầu lại từ đầu (là cảnh báo khi file có đó nhưng không đọc được) và bắt đầu với một danh sách trống; nó không dừng. File này không có bản sao lưu. Không có gì quan trọng bị mất:

- các phiên đang chạy được tìm lại ở vòng quét đầu tiên, nhờ socket dtach của chúng (`/tmp/claude-dtach-*.sock`);
- mọi cuộc trò chuyện vẫn nằm trong thư mục `~/.claude/projects/...` của chính Claude Code, nên `aipager session <name> --continue` trong thư mục của phiên đó sẽ tiếp tục nó (`--resume` cho bạn chọn);
- những gì mất là danh sách các phiên đã kết thúc (`/resume`), các thẻ đang mở, và những điều khác mà aipager nhớ về từng phiên.

Nếu aipager cứ hỏng lúc khởi động, `aipager logs` (hoặc `journalctl --user -u aipager`) cho biết vì sao; hãy chuyển file sang chỗ khác (`mv ~/.claude/aipager-sessions.json ~/aipager-sessions.json.old`) để loại trừ nó.

## <a id="a-session-launch-fails"></a>Một phiên không khởi động được

Một lần khởi động bị dtach từ chối sẽ hiện lý do trong một dòng ở chat (socket đã tồn tại, shell không chạy được, không có pseudo-terminal, tên quá dài, bị từ chối quyền truy cập, thư mục không tồn tại); thông báo riêng của dtach, kể cả các đường dẫn, nằm trong `aipager logs`.

## <a id="aipager-doctor-check-list"></a>Danh sách kiểm tra của `aipager doctor`

Thứ tự là quan trọng: mỗi bước kiểm tra sau giả định các bước trước đã qua. Một bước kiểm tra bị crash vì môi trường bất ngờ sẽ hiện thành một dòng ⚠ duy nhất nêu tên bước kiểm tra và lỗi; các bước còn lại vẫn chạy.

| Bước kiểm tra (khóa `--json`) | Kiểm tra điều gì | Gợi ý khắc phục |
|---|---|---|
| `config_parses` | `aipager.yaml` và `policy.yaml` đọc được; chạy đầu tiên vì mọi bước sau đều đọc cấu hình | lỗi nêu tên file và dòng |
| `config` | `~/.config/aipager/aipager.yaml` tồn tại và có token cùng một chat | `aipager config` |
| `token_valid` | Token dùng được với `getMe` của Telegram | chạy lại `aipager config` |
| `chat_reachable` | Telegram biết chat đã cấu hình (`getChat`; không gửi gì) | mở bot, chạm Start |
| `team` | Các chat và thành viên (hoặc một `team.yaml` kiểu cũ): cho biết chế độ cá nhân hay chế độ làm việc nhóm, và đánh dấu một `team.yaml` cũ bị hỏng hoặc không khớp | `aipager config` |
| `role_shell_access` | Cảnh báo một lần cho mỗi vai trò của thành viên có thể chạy Bash (quy tắc an toàn của nó chỉ làm hết sức có thể, không phải ranh giới; xem [nhóm](groups.md#roles)) | không cho vai trò đó Bash trong `policy.yaml`, hoặc chấp nhận điều đó |
| `peer_messages` | Tin nhắn giữa các phiên Claude: biên nhận của chúng được giữ ở đâu và thư mục đó có riêng tư không, hệ thống này có kiểm tra được thời điểm khởi động của người gửi không, và một cảnh báo cho mỗi vai trò mà một quy tắc cho dùng SendMessage (xem [bảo mật](security.md#messages-between-claude-sessions)) | xóa thư mục biên nhận dùng chung (aipager sẽ tạo lại), hoặc không cho vai trò đó SendMessage |
| `claude` | Tìm chương trình `claude` theo đúng cách mà mọi lần khởi động dùng (`claude_path` trong `aipager.yaml` hoặc `$AIPAGER_CLAUDE_BIN` thắng ngay; nếu không thì bản mới nhất trong `~/.local/bin`, PATH và Homebrew), và liệt kê mọi bản cài KHÁC tìm thấy | cài Claude Code, hoặc đặt `claude_path` / `AIPAGER_CLAUDE_BIN` |
| `claude_auth` | Thử `claude auth status` trong đúng môi trường mà một phiên thật nhận được. **Không bao giờ FAIL**: “chưa đăng nhập” và “chính lần thử bị lỗi” được báo riêng, và không cái nào ngăn một phiên khởi động. Nó cũng cảnh báo khi Claude Code đã được bảo không dùng `ANTHROPIC_API_KEY` của các phiên và không có gì khác đăng nhập cho chúng. | `claude auth login`, hoặc đặt khóa API / `CLAUDE_CODE_OAUTH_TOKEN`; khi đặt `ANTHROPIC_BASE_URL`, khóa của địa chỉ đó ([nhà cung cấp](#using-an-api-key-a-gateway-or-another-provider)) |
| `dtach` | Tìm thấy chương trình `dtach` (`dtach-bin` của chính aipager, hoặc một bản trên PATH) | `uv tool install --reinstall aipager` |
| `hook_scripts` | `aipager-hook` và `aipager-statusline` có trên PATH | `uv tool install --reinstall aipager` |
| `settings_json` | `~/.claude/settings.json` (hoặc `$CLAUDE_CONFIG_DIR/settings.json`) đã nối các hook của aipager; khi có `CLAUDE_CONFIG_DIR`, nó cho biết tệp và giá trị đến từ đâu | `aipager config` |
| `daemon` | aipager đang chạy và socket của nó trả lời; còn hiện trạng thái giới hạn tốc độ của Telegram (xem [ở trên](#the-bot-slowed-down-a-rate-limit-429)) | `aipager start` |
| `service_installed` | Không bắt buộc: file dịch vụ có tồn tại | `aipager service install` |
| `service_unit_path` | Chỉ Linux: `Environment=PATH=` của dịch vụ *đã cài* thực sự chứa thư mục của chương trình claude tìm được, đọc như văn bản, vì doctor không thấy được PATH riêng của systemd từ shell tương tác của người vận hành | `aipager service install --yes` |
| `miniapp` | Mini App có khởi động được không khi nó bật, và, trong lúc aipager đang chạy giữ một tunnel cho nó, tunnel đó có hoạt động không (nếu không: nguyên nhân, các lần thử thất bại và lần thử tới; xem [ở trên](#the-mini-app-link-isnt-working)). **Không bao giờ FAIL**: Mini App là tùy chọn | cách sửa mà nó nêu |

`aipager doctor --json` in ra cùng các bước kiểm tra, theo thứ tự này, với các khóa này (xem [lệnh](commands.md#aipager-doctor---json)).

Chạy `aipager doctor --fix` để tìm và chép thông tin đăng nhập Claude vào `daemon.env` một cách tương tác (cả khi file có đó nhưng chưa chứa thông tin nào), hoặc để ghim `claude_path` khi tìm thấy nhiều hơn một bản cài. Nó chỉ hành động sau khi hỏi. Với một dịch vụ mà PATH thiếu thư mục của claude, chạy `aipager service install --yes`.

## <a id="the-daemon-cant-find-claude-or-picks-the-wrong-install"></a>aipager không tìm thấy `claude`, hoặc chọn sai bản cài

Trước đây có sáu chỗ tìm `claude` một cách độc lập và có thể cho kết quả khác nhau. Giờ tất cả đều đi qua một bộ tìm duy nhất (`aipager/claude_resolve.py`). `claude_path` trong `aipager.yaml`, rồi `$AIPAGER_CLAUDE_BIN`, thắng ngay nếu chúng dùng được. Nếu không, mọi `claude` tìm thấy trong `~/.local/bin`, trên `$PATH` và trong các thư mục của Homebrew đều được kiểm tra, và phiên bản mới nhất thắng (nên đổi thứ tự `$PATH` không đổi lựa chọn khi bản cài kia mới hơn). Chạy `aipager doctor` để xem chính xác nó đã chọn bản nào và còn tìm thấy gì khác; nếu bản sai thắng, hãy ghim bản đúng:

```sh
aipager doctor --fix        # chọn tương tác giữa các bản cài tìm thấy
# hoặc bằng tay:
echo 'claude_path: /home/you/.local/bin/claude' >> ~/.config/aipager/aipager.yaml
```

## <a id="sessions-cant-authenticate-under-the-systemd-service-but-claude-works-fine-in-a-terminal"></a>Các phiên không đăng nhập được dưới dịch vụ systemd, nhưng `claude` chạy tốt trong terminal

Các dịch vụ `systemctl --user` không bao giờ đọc `~/.bashrc` / `~/.profile`, nên một dòng `export CLAUDE_CODE_OAUTH_TOKEN=…` ở đó không bao giờ tới được aipager. Thay vào đó, dịch vụ dùng `LoadCredential=` của systemd, đọc `~/.config/aipager/daemon.env`: một file `KEY=VALUE` đơn giản, quyền 0600, được tạo tự động lần đầu bạn chạy `aipager service install` (chép sang từ một `config.env` kiểu cũ nếu file đó có token, nếu không thì tìm một lần trong shell đăng nhập của bạn, nếu không nữa thì để trống kèm cảnh báo). Nếu nó vẫn trống, `aipager doctor --fix` tìm lại ở cùng những chỗ đó khi bạn đồng ý và thêm dòng tìm được, giữ nguyên các dòng khác của file; nó không bao giờ in token ra. Hoặc tự thêm dòng đó:

```sh
cat ~/.config/aipager/daemon.env          # xem có gì trong đó (hoặc không có gì)
echo 'CLAUDE_CODE_OAUTH_TOKEN=sk-...' >> ~/.config/aipager/daemon.env
chmod 600 ~/.config/aipager/daemon.env
aipager service stop && aipager service start
```

Xem [Mô hình bảo mật: thông tin đăng nhập Claude](security.md#the-claude-credential-what-actually-protects-it) để biết file này bảo vệ được gì và không bảo vệ được gì.

## <a id="using-an-api-key-a-gateway-or-another-provider"></a>Dùng khóa API, gateway hoặc nhà cung cấp khác

aipager chạy Claude Code đúng như bạn đã thiết lập, nên phiên bắt đầu từ Telegram đăng nhập giống như `claude` trong terminal của bạn: bằng đăng nhập claude.ai, khóa API của Anthropic, một gateway (LiteLLM, Vercel, Cloudflare và tương tự) hoặc địa chỉ theo định dạng Anthropic của một công ty khác đặt trong `ANTHROPIC_BASE_URL`. Anthropic chỉ hỗ trợ Claude Code với các mô hình Claude; mô hình khác có thể hoạt động khác đi.

- **Đặt thiết lập ở đâu.** Trong khối `env` của `~/.claude/settings.json` (hoặc `$CLAUDE_CONFIG_DIR/settings.json`), nơi mọi phiên Claude Code đều đọc, hoặc trong `~/.config/aipager/daemon.env`, chỉ các phiên do aipager khởi động mới nhận: mỗi dòng một `KEY=value`, không có dấu ngoặc kép (dấu ngoặc sẽ thành một phần của giá trị). Một dịch vụ (`aipager service install`) không bao giờ đọc profile của shell, nên `export` ở đó không tới được nó. Khởi động lại aipager sau khi đổi `daemon.env`. Các khối `env` trong `.claude/settings.json` và `.claude/settings.local.json` của một thư mục khởi động đáng tin cậy và trong cài đặt được quản lý (`managed-settings.json` và `managed-settings.d/` trong `/etc/claude-code` trên Linux, `/Library/Application Support/ClaudeCode` trên macOS) cũng được tính, giống như với Claude Code.
- **Dùng thiết lập khóa nào.** Với gateway hoặc nhà cung cấp khác, tài liệu của Claude Code khuyên dùng `ANTHROPIC_AUTH_TOKEN`, thứ mà Claude Code không bao giờ hỏi. Với `ANTHROPIC_API_KEY`, nó hỏi một lần “Do you want to use this API key?”, và phiên bắt đầu từ Telegram không trả lời được, nên aipager trả lời trong `~/.claude.json` (hoặc tệp mà `CLAUDE_CONFIG_DIR` đặt nó vào) ngay trước khi phiên bắt đầu:
  - Có, khi khóa được đặt trong `settings.json` hoặc `daemon.env`, hoặc khi không có gì khác đăng nhập được cho phiên.
  - Không, khi khóa chỉ đến từ môi trường mà aipager được khởi động và bạn đã đăng nhập Claude theo cách khác: các phiên của bạn vẫn dùng đăng nhập đó và gói của nó. Muốn dùng khóa thì bật nó trong một phiên terminal có khóa đó, bằng `/config` và “Use custom API key”.
  - Câu trả lời do chính bạn đưa ra được giữ nguyên, trừ câu Không cho một khóa trong `settings.json` hoặc `daemon.env` khi không có gì khác đăng nhập được cho phiên. `aipager doctor` sẽ báo khi một câu Không khiến các phiên không đăng nhập được; bật lại khóa trong terminal bằng `/config` và “Use custom API key”.
- **Màn hình chạy lần đầu.** Ở nơi Claude Code chưa từng chạy xong lần đầu (máy hoặc container mới), aipager đánh dấu đã xong khi phiên có thông tin đăng nhập, để phiên không dừng ở bước chọn giao diện. Nếu không có thông tin đăng nhập nào, hãy chạy `claude` một lần trong terminal và đăng nhập.
- **Mô hình.** Các nút Opus, Sonnet và Haiku gửi `opus`, `sonnet` và `haiku` của Claude Code, và Claude Code ánh xạ chúng sang mô hình của nhà cung cấp khi bạn đặt `ANTHROPIC_DEFAULT_OPUS_MODEL`, `ANTHROPIC_DEFAULT_SONNET_MODEL` và `ANTHROPIC_DEFAULT_HAIKU_MODEL`. Các nút `claude-...` cần nhà cung cấp có các mô hình đó. Mô hình khác thì gõ ở bước chọn mô hình của `/new` hoặc trong Mini App, đúng như nhà cung cấp viết: tối đa 128 ký tự gồm chữ cái, chữ số và `. _ - : / @ ~ ,`, có thể kèm đuôi `[1m]` của Claude Code. `keyboard.json` thay đổi các nút (xem [Bàn phím cố định](commands.md#persistent-keyboard)).
- **`ANTHROPIC_BASE_URL` mà không có khóa.** Khi đó Claude Code gửi đăng nhập claude.ai của bạn tới địa chỉ đó. Hãy đặt cả khóa của nhà cung cấp, trừ khi địa chỉ đó là gateway được dựng để chuyển đăng nhập của bạn tới Anthropic.
- **Không hỗ trợ:** các công cụ chạy Claude Code bằng gói chat của công ty khác (ví dụ một gói ChatGPT) qua proxy cục bộ. Công ty đó chưa chấp thuận Claude Code cho các gói của họ, và dùng như vậy có thể khiến tài khoản đó gặp rủi ro.

**Cấu hình của Claude Code ở thư mục khác (`CLAUDE_CONFIG_DIR`).** Claude Code giữ cài đặt, thông tin đăng nhập, bản ghi và cấu hình chung của nó trong `~/.claude` và `~/.claude.json`, hoặc trong thư mục mà `CLAUDE_CONFIG_DIR` chỉ tới. aipager theo cùng biến đó, nên hook và dòng trạng thái của nó vào `settings.json` mà các phiên của bạn đọc, còn câu trả lời của nó vào tệp mà Claude Code đọc (đã kiểm tra với Claude Code 2.1.303):

- **Đặt nó trong `~/.config/aipager/daemon.env`** rồi khởi động lại aipager. Một dịch vụ không bao giờ đọc profile của shell, nên một `export` chỉ tới được `aipager start` của shell đó. Khi khởi động, daemon gắn hook của nó vào `$CLAUDE_CONFIG_DIR/settings.json` và ghi log `sessions read Claude Code's config from ...`; nếu bạn đổi giá trị khi nó đang chạy, phiên tiếp theo nó khởi động sẽ có hook, và một tệp cài đặt đã mất hook từ lúc đó cũng vậy. Khi không gắn được hook, log ghi `sessions will start without aipager's hooks` và `aipager doctor` cảnh báo.
- **Dùng đường dẫn đầy đủ.** Claude Code nhận giá trị nguyên như vậy: không mở rộng `~`, và một giá trị tương đối (kể cả rỗng) nghĩa là một thư mục bên trong thư mục riêng của mỗi phiên. aipager không ghi gì vào đó: log và `aipager doctor` cảnh báo, `aipager setup` dừng lại kèm cách sửa, và `aipager config` bỏ qua bước Claude Code với một cảnh báo cho thấy cách sửa rồi tiếp tục. Cách sửa cho biết tệp chứa giá trị đó: `daemon.env`, hoặc tệp cài đặt có khối `env` đặt nó.
- **Đặt trong cài đặt của chính Claude Code.** Một `CLAUDE_CONFIG_DIR` trong khối `env` của `~/.claude/settings.json` (hoặc của cài đặt được quản lý) dời tệp cài đặt, thông tin đăng nhập và bản ghi, nhưng không dời `~/.claude.json`. aipager cũng theo điều đó; `aipager doctor` cho biết ở đâu.
- **`aipager config` và `aipager setup`** sửa tệp mà các phiên của daemon đọc: môi trường shell của bạn cộng `daemon.env`. Một `claude` bạn chạy trong shell có giá trị khác sẽ đọc tệp khác và không có hook của aipager; `aipager doctor` cho biết tên tệp đó.
- **Tệp `.config.json` cũ.** Khi `<config folder>/.config.json` đang được dùng (ví dụ, nó tồn tại và không rỗng), Claude Code đọc nó thay cho `.claude.json`, và aipager cũng vậy. Với `CLAUDE_CONFIG_DIR` rỗng, tệp đó sẽ nằm trong thư mục riêng của phiên, và aipager không ghi gì vào đó.
- **Những gì aipager không đọc được.** Cài đặt được quản lý gửi qua profile MDM (macOS), registry của Windows hoặc máy chủ của Claude, và tùy chọn `--settings`. Một khóa hay công tắc nhà cung cấp chỉ đặt ở đó sẽ không được thấy khi aipager trả lời các câu hỏi lúc khởi động; khi đó Claude Code sẽ hỏi, như khi không có aipager.
- **Danh sách chặn.** Các quy tắc mặc định giữ các vai trò bị hạn chế và các tệp được gửi tránh xa thông tin đăng nhập của Claude ghi tên `~/.claude/**` và `~/.claude.json*`. Một `CLAUDE_CONFIG_DIR` ở nơi khác không được chúng bao phủ, nên hãy để nó bên trong `~/.claude` (của image Docker là như vậy) khi những người không phải admin dùng các phiên của bạn ([bảo mật](security.md#who-decides-whether-a-tool-call-runs)).

## <a id="the-daemons-control-socket-moved"></a>Socket điều khiển của aipager đã đổi chỗ

`aipager doctor` / `aipager status` trước đây luôn tìm ở `/tmp/aipager.sock`. Dưới dịch vụ systemd, socket điều khiển giờ nằm ở `$XDG_RUNTIME_DIR/aipager.sock` (chỉ quay về `/tmp` khi không đặt `$XDG_RUNTIME_DIR`: container, WSL1, các bản phân phối tối giản). Chỉ socket này đổi chỗ; socket dtach của từng phiên (`/tmp/claude-dtach-*.sock`) không bị ảnh hưởng. Đặt `AIPAGER_SOCKET_PATH` nếu bạn cần một vị trí cụ thể.

## <a id="update-says-the-restart-would-kill-sessions-killmode"></a>`/update` báo rằng khởi động lại sẽ tắt các phiên (KillMode)

Các file dịch vụ được ghi trước phiên bản này không có dòng `KillMode=`, nên systemd dùng `control-group`: dừng hoặc khởi động lại `aipager.service` sẽ tắt mọi phiên Claude mà aipager đã khởi động. Vì vậy `/update` cài bản mới nhưng không khởi động lại aipager, và liệt kê những phiên mà một lần khởi động lại sẽ làm sập. Sửa một lần:

```
aipager service install
```

Lệnh này ghi lại file dịch vụ với `KillMode=process`, tải lại systemd và khởi động lại aipager, và lần khởi động lại đó đã chạy với cài đặt mới. Kiểm tra bằng `systemctl --user show -p KillMode aipager.service` (`KillMode=process`). Với cài đặt này, systemd ghi các dòng “left-over process” cho các phiên của bạn ở mỗi lần khởi động lại; điều đó là bình thường.

## <a id="aipager-update-cant-find-uv--pipx"></a>`aipager update` không tìm thấy uv / pipx

`aipager update` tìm trình cài đặt theo đường dẫn tuyệt đối trong `PATH` của bạn, cộng thêm `~/.local/bin`, `~/.cargo/bin`, các thư mục của Homebrew, `/usr/bin` và `/bin`. Nếu nó vẫn báo không tìm thấy `pipx`, trình cài đặt đã tạo ra bản aipager này không còn nữa hoặc nằm ở chỗ khác; hãy cài lại bằng công cụ bạn đang có (`pipx install --force aipager`, `uv tool install --reinstall aipager`).

## <a id="update-refused-editable--not-your-install"></a>Cập nhật bị từ chối: bản editable / không phải bản cài của bạn

`/update` và `aipager update` chỉ nâng cấp một bản cài thuộc về người dùng của bạn và ghi được, qua trình cài đặt đã tạo ra nó. Chúng từ chối, và nêu lý do, với:

- một bản sao mã nguồn ở chế độ editable (để phát triển): cập nhật nó bằng `git pull`;
- một bản cài qua Nix, Snap, Docker hoặc gói của hệ điều hành: dùng cách cập nhật riêng của hệ thống đó;
- một bản cài thuộc về người dùng khác (ví dụ một venv của root dưới `/opt`): cập nhật nó với tư cách người dùng đó;
- một bản cài từ một thư mục trên máy (`pipx install /path/to/aipager`): `không cập nhật được từ đây: it was installed from a local folder; update it from that folder`. Kéo bản mới vào thư mục đó rồi cài lại từ đó, hoặc chuyển sang PyPI bằng `pipx install --force aipager`;
- một bản cài mà không biết được trình cài đặt nào (`could not tell which installer owns this aipager`): cài lại bằng `uv tool install aipager` hoặc `pipx install aipager`.

## <a id="update-failed-unexpected-argument---refresh"></a>Cập nhật thất bại: unexpected argument '--refresh'

aipager 1.0.0 trở về trước chạy `uv tool upgrade aipager --refresh`, mà không bản uv nào chấp nhận, nên mọi lần cập nhật một bản cài uv đều dừng với `error: unexpected argument '--refresh' found` và không khởi động lại gì. Các phiên bản mới hơn chạy `uv tool upgrade aipager`. Để vượt qua một lần, hãy cập nhật từ một terminal trên máy đó (`aipager update` ở các phiên bản đó cũng gặp cùng vấn đề):

```
uv tool upgrade aipager
systemctl --user restart aipager.service
```

Khi không có dịch vụ (hoặc trên macOS), hãy khởi động lại aipager theo cách bạn đã khởi động nó.

## <a id="claude-code-update-installed-with-npm-into-a-folder-you-cant-write-to"></a>Cập nhật Claude Code: được cài bằng npm vào một thư mục bạn không ghi được

Một bản Claude Code cài bằng `sudo npm install -g` nằm trong thư mục mà chỉ root sửa được (như `/usr/lib/node_modules`), nên `claude update` chạy với người dùng của bạn sẽ thất bại với `global folder isn't writable`. `/update` và Mini App hiện bản mới hơn với `không cập nhật được từ đây: installed with npm into a folder your user can't write to` và không có nút nào cho nó. Hãy chạy `claude install` một lần, bằng đúng tài khoản người dùng đang chạy aipager: nó chuyển sang trình cài đặt riêng của Claude Code trong thư mục home của bạn, thứ cập nhật được mà không cần sudo. Sau đó khởi động lại aipager (`systemctl --user restart aipager.service`, hoặc theo cách bạn đã khởi động nó): một aipager đang chạy giữ bản Claude Code nó tìm thấy lúc khởi động, và sau khi khởi động lại nó lấy bản mới nhất tìm được. Nếu `claude_path` trong `aipager.yaml` (`aipager doctor --fix` có thể đặt nó) hoặc `AIPAGER_CLAUDE_BIN` trỏ tới bản npm, hãy trỏ nó tới `~/.local/bin/claude` hoặc xóa nó trước, vì chúng luôn thắng.

## <a id="updated-but-the-version-didnt-change"></a>Đã cập nhật nhưng phiên bản không đổi

Một bản cài pipx tạo từ một URL git được nâng cấp từ nguồn git đó, không phải từ PyPI. Khi nguồn không có gì mới hơn, `/update` báo `✅ aipager đã ở bản A - bản cài pipx này được cập nhật từ nguồn git của nó, và ở đó không có bản mới hơn.`. Hãy push hoặc chọn bản mới ở đó, hoặc chuyển sang PyPI bằng `pipx install --force aipager`.

**Khi không có dịch vụ**, một aipager không được trình quản lý dịch vụ nào khởi động lại (`aipager start` trong một terminal hoặc tmux, Docker, launchd) cài bản cập nhật nhưng vẫn chạy mã cũ cho tới khi khởi động lại. Lúc đó `/update` báo `aipager B đã được cài và đang chờ khởi động lại (đang chạy A).`, và các hook của Claude Code, vốn khởi động mới ở mỗi sự kiện, có thể đã chạy B: chủ sở hữu nhận một thông báo rằng bản cập nhật mới xong một nửa (hai phút sau khi các hook chạy B lần đầu, nên một lần khởi động lại ngay sau khi cài sẽ không bao giờ hiện nó, và khi không còn việc nào đang chạy trong chat riêng của chủ sở hữu). Khi aipager đã chạy B, thông báo đó đổi thành `✅ Bản cập nhật aipager đã xong: aipager giờ đang chạy B.`, không còn nút của nó. Chạm **🔄 Khởi động lại ngay** (trong tin nhắn cập nhật, trong thông báo, hoặc trong **Cài đặt → Cập nhật** của Mini App). aipager chờ tới khi không còn việc nào đang chạy, dừng gọn gàng và khởi động phiên bản mới tại chỗ: cùng tiến trình trong cùng terminal, cửa sổ tmux hoặc container, với cùng lệnh và cùng môi trường.

Nếu khởi động tại chỗ thất bại, một bản sao tách riêng sẽ khởi động aipager khi tiến trình cũ đã thoát. Đầu ra của nó khi đó đi vào log tự khởi động lại (`aipager.log` trong thư mục của phiên bản cài, hoặc `/tmp/aipager.log`) thay vì terminal của bạn, và log của aipager nêu lệnh cần chạy nếu bản sao đó không quay lại. Nếu chính trình thông dịch đã mất (môi trường của nó đã bị xóa), hoặc không khởi động được gì, aipager thoát với mã 1, log của aipager kết thúc bằng `restart.failed:` cùng lệnh cần chạy, và lần khởi động tiếp theo sẽ thông báo bản cập nhật.

Khi không có nút **Khởi động lại ngay**, tin nhắn đưa ra các bước cho cách cài của bạn: trong terminal hoặc tmux, nhấn Ctrl+C rồi chạy `aipager start`; trên macOS, `launchctl kickstart -k gui/<uid>/com.aipager.daemon`; trong Docker, `docker restart <container>` trên máy tính (ngoài container). Tạo lại một container Docker (`docker compose up` sau `down`, hoặc `docker run` lần nữa) sẽ khởi động nó từ image, điều này mang lại phiên bản aipager trong image đó: để giữ một aipager mới hơn, hãy dùng một image mới hơn.

Image đặt `CLAUDE_CONFIG_DIR=/home/aipager/.claude`, nên cấu hình chung của Claude Code (`.claude.json`: độ tin cậy của thư mục, trạng thái lần chạy đầu, câu trả lời về khóa API, tài khoản của bạn và các máy chủ MCP của người dùng) được giữ trong volume `.claude` cùng phần còn lại và vẫn còn khi container được tạo lại. Các image trước giữ nó ở `/home/aipager/.claude.json`, bên trong chính container. Ở lần khởi động đầu của image mới, tệp cũ không được đọc: thông tin đăng nhập của bạn trong `.credentials.json` của volume vẫn dùng được, và aipager trả lời lại các câu hỏi về độ tin cậy của thư mục và lần chạy đầu khi một phiên bắt đầu, nhưng các máy chủ MCP của người dùng đã thêm bằng `claude mcp add --scope user` phải thêm lại. Nếu bạn bind-mount `~/.claude` của máy chủ (như các lệnh trong README), tệp sẽ xuất hiện ở đó dưới tên `~/.claude/.claude.json`; Claude Code trên máy chủ không đọc nó (nó dùng `~/.claude.json`). Một named volume giữ hai cái tách riêng.

## <a id="the-daemon-didnt-come-back-after-an-update"></a>aipager không chạy lại sau khi cập nhật

Lần nâng cấp kiểm tra rằng bản mới import được trước khi khởi động lại gì, nhưng nếu aipager mới vẫn không khởi động được, systemd sẽ thử lại mỗi 5 giây. Xem nguyên nhân:

```
journalctl --user -u aipager.service -n 50
```

Cài lại bản trước đó bằng cùng trình cài đặt, rồi khởi động lại:

```
pipx install --force aipager==<previous>        # hoặc:
uv tool install --force aipager==<previous>     # hoặc:
<venv>/bin/python -m pip install aipager==<previous>
systemctl --user restart aipager.service
```

Một bản cài pipx từ đường dẫn trên máy: `pipx install --force /path/to/aipager` ở commit cũ. Nếu còn một thông báo cũ đang chờ, xóa nó bằng `rm -f ~/.local/share/aipager/update-restart.json` (dù sao nó cũng bị bỏ qua sau 24 giờ); `~/.local/share/aipager/update.lock` chỉ là một file khóa và xóa an toàn khi không có lần cập nhật nào đang chạy.

## <a id="an-update-was-interrupted-when-aipager-shut-down"></a>“Một lần cập nhật đã bị ngắt khi aipager tắt”

aipager đã dừng (hoặc được khởi động lại) trong lúc `/update` đang cài, và trình cài đặt cũng bị dừng theo, nên bản cài có thể mới được ghi một nửa. Nếu aipager hoặc Claude Code chạy không ổn, hãy sửa: với aipager, chạy lệnh cài lại trong tin nhắn (ví dụ `pipx install --force aipager`) rồi `systemctl --user restart aipager.service`; với Claude Code, chạy lại `claude update`.

Một lần chạm “Khởi động lại ngay” mà không khởi động lại được aipager (khi không có dịch vụ) để lại `restart.failed:` trong log của aipager cùng lệnh cần chạy; hãy chạy lệnh đó, và aipager mới sẽ thông báo bản cập nhật.

## <a id="a-chat-is-in-the-wrong-language"></a>Một chat đang dùng sai ngôn ngữ

Ngôn ngữ của aipager đến từ lựa chọn của chat, không phải từ các tin nhắn trong đó. Mở `/language` trong chat đó và chọn ngôn ngữ bạn muốn: lựa chọn này thắng mọi thứ khác. Trong chat riêng, **Tự động** đi theo ngôn ngữ của ứng dụng Telegram của bạn (Cài đặt → Ngôn ngữ trong Telegram); một ngôn ngữ mà aipager không có sẽ hiện bằng tiếng Anh. Một chat riêng đã có từ trước khi có ngôn ngữ thì vẫn dùng tiếng Anh cho tới khi bạn chọn một ngôn ngữ. Một nhóm dùng tiếng Anh cho tới khi một quản trị viên chọn ngôn ngữ cho nó. Ngôn ngữ chỉ đổi chữ của chính aipager: Claude trả lời bằng ngôn ngữ bạn viết cho nó, bất kể aipager hiện gì. Xem [Ngôn ngữ](commands.md#languages).

## <a id="the-bot-description-is-not-the-one-i-wrote"></a>Mô tả của bot không phải mô tả tôi đã viết

aipager đặt mô tả và mô tả ngắn của bot bằng mỗi ngôn ngữ mà nó nói được, cho những người có ứng dụng Telegram dùng ngôn ngữ đó, và Telegram hiện chữ đó cho họ thay vì chữ bạn đã viết trong BotFather. aipager chỉ làm vậy khi bạn chưa có mô tả của riêng mình, nên một mô tả bạn viết trước khi cài bản này sẽ đến được với mọi người. Nếu bạn viết nó sau khi aipager đã đặt mô tả của nó, những người dùng các ngôn ngữ đó vẫn thấy mô tả của aipager. Để họ thấy mô tả của bạn, hãy xóa chữ của aipager cho từng ngôn ngữ qua Bot API (`setMyDescription` và `setMyShortDescription` với chữ rỗng và `language_code` đó); aipager không bao giờ đặt lại nó khi mô tả của bạn còn đó.

## <a id="aipager-says-languagesjson-could-not-be-used"></a>aipager báo không dùng được languages.json

aipager giữ những gì nó biết về ngôn ngữ (ai đã ở đây trước khi có ngôn ngữ, ngôn ngữ Telegram gần nhất nó thấy ở từng người, và lời đề nghị một lần cùng dòng chào đầu tiên đã được gửi chưa) trong `~/.local/state/aipager/languages.json`. Nếu file đó không đọc được, aipager chuyển nó sang `languages.json.bad-<time>` trong cùng thư mục, ghi một cảnh báo vào log (lặp lại ở mỗi lần khởi động cho tới khi bạn quyết định), và giữ mọi chat ở tiếng Anh, không có lời đề nghị đổi ngôn ngữ, cho tới khi bạn quyết định: đặt file cũ trở lại nếu bạn sửa được nó, hoặc xóa `languages.json` rồi khởi động lại, và aipager lại coi mọi người nó biết là người đã có từ trước (tiếng Anh cho tới khi họ chọn). Ngôn ngữ mà ai đó đã chọn không nằm trong file này và không bao giờ bị mất.

## <a id="right-to-left-text-looks-wrong"></a>Chữ viết từ phải sang trái trông bị sai

Trong tiếng Ba Tư và tiếng Ả Rập, aipager đặt các dấu chỉ hướng vô hình vào chữ của chính nó để mỗi dòng đọc từ phải sang trái, và giữ tên phiên, lệnh và mã từ trái sang phải. Nếu một dòng vẫn trông lộn xộn, thường là do ứng dụng Telegram vẽ chữ trộn hai hướng theo cách khác: hãy xem thử trên một ứng dụng khác (điện thoại so với Desktop hoặc Web) trước khi báo lỗi. Câu trả lời của chính Claude được hiện đúng như Claude viết, không thêm dấu nào.

## <a id="a-translated-keyboard-word-does-nothing-in-another-chat"></a>Một chữ đã dịch trên bàn phím không có tác dụng trong chat khác

Bàn phím trả lời của mỗi chat dùng ngôn ngữ của chat đó. Các chữ trên bàn phím chính (status, stop, new, kill và các chữ còn lại) được hiểu ở mọi chat, bằng mọi ngôn ngữ, và chữ tiếng Anh luôn dùng được. Chữ trên nút mẫu hay nút lệnh thì khác: gõ trong một chat đặt ngôn ngữ khác, nó là một tin nhắn cho Claude chứ không phải một nút bấm, nên chữ “Xóa cuộc trò chuyện” tiếng Việt không bao giờ chạy `/clear` trong một chat tiếng Ba Tư hay tiếng Anh. Hãy dùng chính nút đó, hoặc lệnh tiếng Anh (`/clear`). Nếu bàn phím trông cũ sau khi ngôn ngữ của chat đã đổi, gửi `/start` để nhận bàn phím hiện tại. Một chữ cũng là tên của một phiên của bạn sẽ nói chuyện với phiên đó. `/mode` luôn hiểu `ask`, `auto` và `full` là chế độ, và chỉ hiểu một chữ chế độ đã dịch là tên phiên khi có một phiên đang chạy mang đúng tên đó.

## <a id="still-stuck"></a>Vẫn chưa xong?

Gửi một báo cáo sự cố: chạm **Báo cáo sự cố** dưới `/help` trong chat riêng của bạn với bot, hoặc chạy `aipager report` trong terminal. Bạn thấy toàn bộ báo cáo trước khi có gì được gửi, và nó không chứa chat, tin nhắn, tên, đường dẫn hay token nào (xem [Báo cáo sự cố](problem-reports.md)). Sau khi gửi, bạn nhận được một mã tham chiếu như `ap1-7c41d09e2b3a`.

Sau đó, nếu muốn trao đổi, hãy mở một issue tại [github.com/dev-aly3n/aipager/issues](https://github.com/dev-aly3n/aipager/issues) và ghi mã tham chiếu đó. Xin đừng dán đầu ra của `aipager doctor` hay `aipager logs` vào issue: chúng chứa ID chat của bạn, đường dẫn trong thư mục home của bạn, tên phiên và phần đầu các tin nhắn của bạn. Nếu cần một dòng log, nhà phát triển sẽ xin đúng dòng đó, và bạn có thể xóa những gì riêng tư khỏi nó trước.

## <a id="see-also"></a>Xem thêm

- [Kiến trúc](architecture.md): mỗi phần làm gì.
- [Mô hình bảo mật](security.md): aipager chạm vào những gì và không chạm vào những gì.
