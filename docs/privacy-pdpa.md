# Privacy & PDPA checklist

โปรแกรมเก็บกิจกรรมผู้ใช้ = การ.process ข้อมูลส่วนบุคคลตาม PDPA
รายการนี้คือเกณฑ์ขั้นต่ำก่อน pilot จริงทุกครั้ง

## ขออนุมัติก่อน deploy

- [ ] มี company policy การ monitoring ที่ HR/Legal อนุมัติแล้ว
- [ ] แจ้งพนักงานเป็นลายลักษณ์อักษร: เก็บอะไร, ทำไม, เก็บนานแค่ไหน, ใครเข้าถึงได้
- [ ] ผู้ใช้แต่ละคนให้ consent ด้วย app เอง (`workforce-agent consent --grant`)
- [ ] มีขั้นตอน withdrawal ความยินยอม (`consent --revoke`) และ agent หยุดทำงานทันที

## การเก็บข้อมูล (data minimization)

- [x] เก็บเฉพาะ metadata: app, window title, idle — ไม่เก็บ keystroke
- [x] ไม่ record จอ/เสียง (phase ถัดไปถ้าจะเพิ่ม screenshot ต้องผ่าน Legal ก่อน)
- [x] หน้าต่างที่มี credential keywords ถูก drop ก่อนลง disk
- [x] deny_apps สำหรับเครื่องมือที่อาจมีข้อมูลส่วนตัว (remote control, messenger)
- [ ] BYOD: ห้ามใช้จนกว่าจะผ่าน Legal + มี policy แยกชัดเจน

## Retention & rights

- [x] `retention_days` (ค่าเริ่มต้น 30) พร้อมคำสั่ง `prune` ลบอัตโนมัติ
- [ ] ทดสอบสิทธิ์ data subject: ดูข้อมูลของตัวเองได้ / ขอแก้ไข / ลบได้
- [ ] กำหนดผู้ดูแลข้อมูล (DPO หรือ ผู้รับผิดชอบที่แต่งตั้ง)

## ความปลอดภัย

- [ ] upload ทุกครั้งผ่าน TLS + bearer token ต่อเครื่อง (ไม่ใช้ password กลาง)
- [ ] token เก็บใน environment variable เท่านั้น ไม่ hardcode ใน config/โค้ด
- [ ] audit log ฝั่ง server: ใคร query/แก้ไข/ลบข้อมูลเมื่อไหร่
- [ ] access store จำกัดเฉพาะทีมที่จำเป็น (least privilege)

## สิ่งที่ห้ามทำเด็ดขาด

- การเก็บ keystroke หรือเนื้อหา screenแม้เพียงเพื่อ train AI
- การ monitoring ที่ซ่อนเร้นโดยไม่แจ้งผู้ใช้
- ใช้ข้อมูลนี้ประเมิน performance พนักงานโดยไม่ผ่าน HR/Legal
- ส่งข้อมูลออก cloud ภายนอกโดยไม่ผ่าน security review