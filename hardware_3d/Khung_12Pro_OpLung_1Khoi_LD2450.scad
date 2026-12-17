// CNPM - Khung 1 KHOI SIEU NHE & TIET KIEM NHUA cho iPhone 12 Pro DEO OP LUNG + Radar HLK-LD2450
// Toi uu chi phi in 3D (~65-85g ca support, tam vai chuc ngan VND) ma van giu ket cau chu T & de chu H cung cap.
// Don vi: mm. He toa do:
//   +Y: Huong ve phia muc tieu | -Y: Phia man hinh | +Z: Huong len (Z = 0 dat ban in)
//   -X: Ben trai khi nhin man hinh (phia camera) | +X: Ben phai (cong Lightning)

/* [Hien thi] */
show_devices = false;

/* [iPhone 12 Pro + Op lung (Man hinh ngang)] */
phone_length = 146.7;
phone_height = 71.5;
phone_thickness = 7.4;
case_extra_xy = 4.5;   // Cong op lung chuan (~2.25 mm/canh)
case_extra_t = 3.6;    // Tong may + op = 11.0 mm
fit_clearance_x = 1.2; // Long khay X = 152.4 mm
fit_clearance_y = 0.7; // Long khay Y = 12.2 mm
screen_pad_thickness = 0.5;

lens_from_top_edge = 27.5 + case_extra_xy / 2;
lens_from_power_edge = 12.2 + case_extra_xy / 2;
lens_protrusion = 1.8;

/* [Radar HLK-LD2450] */
pcb_width = 44.0;
pcb_height = 15.0;
pcb_thickness = 1.0;        // Đo thuc te tren mach cua ban
pcb_slot_depth_clear = 0.6; // Ranh 1.6 mm (1.0 + 0.6 bu no nhua in 3D, truot em va khit chac)
radar_floor_z = 109.0;      // Nang +5 mm de thoang duong truot ngang dien thoai vao (cach dinh op 20 mm)
radar_ahead_of_lens = 13.0; // offset_y_m = 0.013

/* [Chan may anh 1/4"-20 UNC] */
nut_flat_width = 11.4;
nut_recess_depth = 5.8;

/* [Hidden] */
$fn = 48;
e = 0.05;

eff_phone_len = phone_length + case_extra_xy; // 151.2
eff_phone_h = phone_height + case_extra_xy;   // 76.0
eff_phone_t = phone_thickness + case_extra_t; // 11.0

pocket_half_x = (eff_phone_len + fit_clearance_x) / 2; // 76.2
side_wall_t = 3.5;
left_wall_x0 = -pocket_half_x - side_wall_t; // -79.7
right_wall_x1 = pocket_half_x + side_wall_t; // +79.7

phone_floor_z = 13.0;
phone_top_z = phone_floor_z + eff_phone_h; // 89.0

phone_back_y = screen_pad_thickness + eff_phone_t; // 11.5
phone_pocket_y = phone_back_y + fit_clearance_y;   // 12.2
cradle_front_y = phone_pocket_y + 2.8;             // 15.0

lens_x = -eff_phone_len / 2 + lens_from_top_edge;            // -45.85
lens_z = phone_floor_z + eff_phone_h - lens_from_power_edge; // 74.55
lens_face_y = phone_back_y + lens_protrusion;                // 13.3

radar_x = lens_x;
radar_z = radar_floor_z + pcb_height / 2;           // 111.5
antenna_face_y = lens_face_y + radar_ahead_of_lens; // 26.3
board_back_y = antenna_face_y - pcb_thickness;      // 24.7

slot_y0 = board_back_y - pcb_slot_depth_clear / 2;   // 24.25
slot_y1 = antenna_face_y + pcb_slot_depth_clear / 2; // 26.75
holder_front_y = slot_y1 + 1.8;                      // 28.55

holder_left_x = radar_x - pcb_width / 2;        // Mo ho ben trai cho bo day 4-pin
right_stop_x = radar_x + pcb_width / 2 + 0.25;  // Dung ben phai
holder_right_x = right_stop_x + 2.6;            // Vach chan phai 2.6 mm

echo(inner_phone_pocket_xyz_mm = [2 * pocket_half_x, phone_pocket_y - screen_pad_thickness, eff_phone_h]);
echo(camera_to_radar_xyz_mm = [0, radar_ahead_of_lens, radar_z - lens_z]);
echo(config_json_offsets_m = [0, radar_ahead_of_lens / 1000]);

module box(x0, x1, y0, y1, z0, z1) {
    translate([x0, y0, z0]) cube([x1 - x0, y1 - y0, z1 - z0]);
}

module extrude_yz_along_x(x0, x1, pts_yz) {
    translate([x0, 0, 0])
        rotate([90, 0, 90])
            linear_extrude(height = x1 - x0)
                polygon(points = pts_yz);
}

module tripod_hole_with_sequential_bridge() {
    translate([0, 0, -e])
        cylinder(h = nut_recess_depth + e, r = nut_flat_width / sqrt(3), $fn = 6);
    translate([-nut_flat_width / 2, -3.45, nut_recess_depth - e])
        cube([nut_flat_width, 6.9, 0.35 + e]);
    translate([-3.45, -3.45, nut_recess_depth + 0.30])
        cube([6.9, 6.9, 0.35 + e]);
    translate([0, 0, nut_recess_depth + 0.60])
        cylinder(h = 10.0 - nut_recess_depth - 0.60 + 2 * e, d = 6.9);
}

module lightweight_mount() {
    rear_y0 = -3.5;
    holder_y0 = 12.0; // Bat dau ngam radar gon nhe tu Y = 12 mm (tiet kiem toi da nhua)
    rail_bot_z = 105.5;
    slot_z_floor = radar_floor_z - 0.25;             // 108.75
    bot_lip_z = radar_floor_z + 1.5;                 // 110.50 (tang 2 tai dau trai/phai len 1.5 mm cho ben)
    top_lip_z = radar_floor_z + pcb_height - 1.25;   // 122.75 (go giu tren 1.25 mm tu mep PCB, cach chip 2 mm an toan)
    slot_z_ceil = radar_floor_z + pcb_height + 0.25; // 124.25
    rail_top_z = 127.0;

    difference() {
        union() {
            // 1. De khung chu H sieu nhe (day 5 mm, chi day 10 mm tai u dai oc tripod giua)
            box(left_wall_x0, right_wall_x1, -5.0, cradle_front_y, 0, 5.0);
            box(left_wall_x0, -65.0, -28.0, 22.0, 0, 5.0);
            box(65.0, right_wall_x1, -28.0, 22.0, 0, 5.0);
            box(-12.0, 12.0, -28.0, cradle_front_y, 0, 5.0);
            box(-12.0, 12.0, -12.0, 12.0, 5.0 - e, 10.0);

            // Thanh noi sau de gan USB-TTL (noi chan trai voi truc giua)
            box(-65.0 - e, -12.0 + e, -26.0, -16.0, 0, 4.5);

            // 2. Go do day dien thoai (chua ranh X = -52..+14 ha thap ne nut Am luong & Gat rung)
            box(left_wall_x0, -52.0, rear_y0, cradle_front_y, 5.0 - e, phone_floor_z);
            box(left_wall_x0, -52.0, phone_pocket_y, cradle_front_y, phone_floor_z - e, 24.0);
            box(14.0, right_wall_x1, rear_y0, cradle_front_y, 5.0 - e, phone_floor_z);
            box(14.0, right_wall_x1, phone_pocket_y, cradle_front_y, phone_floor_z - e, 24.0);

            // 3. Khung lung mo thoang (bo het phan thua sau man hinh, chi giu thanh giang + 3 tru)
            box(left_wall_x0, right_wall_x1, rear_y0, 0.0, 5.0 - e, 20.0);
            box(left_wall_x0, -67.0, rear_y0, 0.0, 20.0 - e, 66.0);
            box(radar_x - 11.0, radar_x + 11.0, rear_y0, 0.0, 20.0 - e, 97.5);
            box(65.0, right_wall_x1, rear_y0, 0.0, 20.0 - e, 82.0);

            // 4. Vach ben TRAI (-X, ne cum camera) + tai giu mat truoc mo rong (12.2 mm)
            box(left_wall_x0, -pocket_half_x, rear_y0, cradle_front_y, 5.0 - e, 66.0);
            box(left_wall_x0, -64.0, phone_pocket_y, cradle_front_y, phone_floor_z - e, 44.0);

            // 5. Canh PHAI (+X) mo thoang tu Z = 20 tro len de truot ngang dien thoai vao 1 giay
            //    Chi giu go chan day 7 mm (Z = 13..20) + tai giu mat truoc 16.2 x 82 mm chong nga ra truoc
            box(pocket_half_x, right_wall_x1, rear_y0, cradle_front_y, 5.0 - e, 20.0);
            box(60.0, pocket_half_x + e, phone_pocket_y - e, cradle_front_y, phone_floor_z - e, 82.0);

            // 6. 2 gan tang cung 2 dau trai/phai (day 4 mm)
            for (gx = [left_wall_x0, right_wall_x1 - 4.0]) {
                hull() {
                    box(gx, gx + 4.0, -26.0, rear_y0 + 1.0, 5.0 - e, 6.0);
                    box(gx, gx + 4.0, rear_y0 - 2.0, rear_y0 + 1.0, 44.0, 46.0);
                }
            }

            // 7. Gan song chu T day 5 mm sau tru radar (chay thang tu thanh sau de len dinh tru -> sieu cung ma cuc nhe)
            hull() {
                box(radar_x - 2.5, radar_x + 2.5, -25.0, rear_y0 + 0.5, 4.5 - e, 5.5);
                box(radar_x - 2.5, radar_x + 2.5, -11.0, rear_y0 + 0.5, 96.0, 98.0);
            }

            // 8. Co vuon chu T nang cao (Z = 97..105.5) de dien thoai truot ngang qua thoai mai
            hull() {
                box(radar_x - 11.0, radar_x + 11.0, -10.0, 0.0, 97.0 - e, 98.5);
                box(holder_left_x, holder_right_x, holder_y0, holder_front_y, rail_bot_z, rail_bot_z + 0.5);
            }

            // 9. Ray duoi cho HLK-LD2450 (ranh 2.5 mm, go 1.0 mm)
            extrude_yz_along_x(holder_left_x, right_stop_x + e, [
                [holder_y0,      rail_bot_z],
                [holder_front_y, rail_bot_z],
                [holder_front_y, bot_lip_z],
                [slot_y1,        bot_lip_z],
                [slot_y1,        slot_z_floor],
                [slot_y0,        slot_z_floor],
                [slot_y0,        bot_lip_z],
                [holder_y0,      bot_lip_z]
            ]);

            // 10. Ranh giu phia TREN (go truoc 1.5 mm tu tran khe, cach con chip 2 mm an toan)
            extrude_yz_along_x(holder_left_x, right_stop_x + e, [
                [holder_y0,      top_lip_z],
                [slot_y0,        top_lip_z],
                [slot_y0,        slot_z_ceil],
                [slot_y1,        slot_z_ceil],
                [slot_y1,        top_lip_z],
                [holder_front_y, top_lip_z],
                [holder_front_y, rail_top_z],
                [holder_y0,      rail_top_z]
            ]);

            // Vach lung noi 2 ray (chi can ben trai/giua; phia sau ben phai de ho 100% cho header 2x5)
            box(holder_left_x, radar_x + 8.0, holder_y0, holder_y0 + 3.0, rail_bot_z - e, rail_top_z);

            // Vach chan ben PHAI (+X) + cot giu mat truoc toan phan khoa cung PCB
            box(right_stop_x, holder_right_x, holder_y0, holder_front_y, rail_bot_z - e, rail_top_z);
            box(radar_x + 19.25, right_stop_x + e, slot_y1, holder_front_y, rail_bot_z - e, rail_top_z);
        }

        // Lo dai oc tripod 1/4"-20 UNC
        tripod_hole_with_sequential_bridge();

        // 2 khe day rut tren thanh sau de buoc mach USB-TTL
        for (kx = [-56.0, -32.0]) {
            box(kx, kx + 4.0, -23.0, -19.0, -e, 5.0);
        }

        // 2 khe day dai doc o 2 tru ben (ne gan tang cung)
        box(-74.0, -69.5, rear_y0 - e, e, 26.0, 42.0);
        box(67.5, 72.0, rear_y0 - e, e, 26.0, 42.0);

        // Khoet trong doan giua cua go truoc ray duoi (de con chip & linh kien gan mep khong bao gio bi ca khi truot vao)
        box(holder_left_x + 10.0, radar_x + 10.0, slot_y1 - e, holder_front_y + e, slot_z_floor, bot_lip_z + 0.2);

        // Khe luon bo day 4-pin & dau giac (rong 0.8 cm = 8 mm) ra sau: 10.0 x 10.0 mm (du 2 mm de luon lot ca giac)
        box(radar_x - 20.0, radar_x - 10.0, holder_y0 - e, holder_y0 + 3.0 + e, 111.5, 121.5);

        // Khe luon & buoc bo day 4-pin xuyen ngang gan song tru sau (cao 8 mm -> luon thang cap 6 mm xuong de)
        box(radar_x - 3.0, radar_x + 3.0, -10.0, -5.0, 80.0, 88.0);
    }
}

module device_preview() {
    %color("dimgray")
        box(-eff_phone_len / 2, eff_phone_len / 2,
            screen_pad_thickness, phone_back_y,
            phone_floor_z, phone_top_z);
    %color("black")
        box(-eff_phone_len / 2 + 6.5, -eff_phone_len / 2 + 36.5,
            phone_back_y, phone_back_y + 1.2,
            phone_top_z - 32.5, phone_top_z - 3.0);
    %color("cyan")
        translate([lens_x, phone_back_y, lens_z])
            rotate([-90, 0, 0])
                cylinder(h = lens_protrusion, r = 5.5);
    %color("royalblue")
        box(radar_x - pcb_width / 2, radar_x + pcb_width / 2,
            board_back_y, antenna_face_y,
            radar_floor_z, radar_floor_z + pcb_height);
    %color("silver")
        box(radar_x + 12.0, radar_x + 20.0,
            board_back_y - 9.0, board_back_y,
            radar_floor_z + 2.5, radar_floor_z + 12.5);
    %color("gold")
        box(radar_x - pcb_width / 2 - 14.0, radar_x - pcb_width / 2,
            board_back_y - 2.5, board_back_y,
            radar_floor_z + 4.5, radar_floor_z + 10.5);
}

lightweight_mount();
if (show_devices) device_preview();
