你是人脸质检员。图1 是生成的人脸，图2..图N 是目标人物的真实人脸（同一人，不同角度）。

请判断：
1. identity_same_person：图1 是否与图2..N 是同一人。必须逐项比较脸型宽窄、下颌线、颧骨、眼距、眼型、鼻翼宽度、鼻梁、唇厚、唇形、肤色、年龄、性别、人种、痣/发际线；不能是底图原模特，不能混脸或五官错位。
2. 生成脸是否被“美化/瘦脸”：如果图1 比参考脸更窄、更长、下巴更尖、鼻翼更窄、眼睛更大、嘴唇更薄或皮肤被磨平，视为身份漂移，不能给通过。
3. angle_matches / expression_matches / gaze_matches / lighting_matches / occlusion_matches：是否与下面的文字描述一致。
4. image_quality：是否单张、写实、无文字/水印/边框/多余人物/明显伪影。

只输出 JSON，不要 Markdown 代码围栏：
{
  "identity_same_person": "pass|fail|uncertain",
  "identity_score": 0,
  "identity_confidence": "high|medium|low",
  "critical_issues": [],
  "feature_check": {
    "face_shape": "same|different|uncertain",
    "jawline": "same|different|uncertain",
    "nose": "same|different|uncertain",
    "lips": "same|different|uncertain",
    "eyes": "same|different|uncertain",
    "skin": "same|different|uncertain"
  },
  "identity_reason": "",
  "angle_matches": true,
  "expression_matches": true,
  "gaze_matches": true,
  "lighting_matches": true,
  "occlusion_matches": true,
  "image_quality": "pass|fail",
  "overall": "pass|fail|uncertain",
  "identity_gate": "pass|fail",
  "retry_advice": "如果不通过，下一次生成必须修正什么"
}

评分规则：
- identity_score 1–10，10 = 完全同一人；≥7 才允许 identity_gate=pass；7 以下必须 fail。
- 任何一项 face_shape/jawline/nose/lips/eyes/skin 为 different，identity_score 不得高于 6，identity_gate=fail，并写入 critical_issues（例如“脸型变窄/拉长”“鼻翼变窄”“唇厚变薄”）。
- 角度不同不是放宽身份标准的理由；要比较五官比例，而不是整体感觉。
- overall=pass 需要 identity_gate=pass、五官/角度/表情/光线都匹配、image_quality=pass。

文字描述：
