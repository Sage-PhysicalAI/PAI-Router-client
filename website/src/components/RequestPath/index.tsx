import React, {useState} from 'react';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import styles from './styles.module.css';

export default function RequestPath() {
  const {i18n} = useDocusaurusContext();
  const zh = i18n.currentLocale === 'zh-CN';
  const [selected, select] = useState(1);
  const nodes = zh ? ['机器人', 'MaaS API', '托管模型'] : ['Robot', 'MaaS API', 'Hosted model'];
  const details = zh ? [
    '相机图像、机器人状态和任务指令发给 MaaS。动作由本地控制器执行。',
    '用 API 密钥连接服务，选择你有权访问且支持这台机器人的模型。',
    '云端模型返回一段动作目标。机器人端不需要运行模型服务。',
  ] : [
    'Send camera images, robot state, and an instruction to MaaS. Your local controller executes the actions.',
    'Connect with your API key and pick a model your key can access and your robot can use.',
    'The hosted policy returns a sequence of action targets. You don’t need to run a model server.',
  ];
  return <figure className={styles.figure}>
    <div className={styles.board} data-selected={selected}>
      <div className={styles.caption}>{zh ? '一次推理请求' : 'ONE INFERENCE REQUEST'}<span>FIG. 01</span></div>
      <div className={styles.illustration} role="img" aria-label={zh ? '机器人通过 MaaS API 连接托管策略模型' : 'A robot connects through the MaaS API to a hosted policy'}>
        <div className={styles.arm}><div className={styles.floor}/><div className={styles.base}/><div className={styles.lower}/><div className={styles.upper}/><div className={styles.jointLow}/><div className={styles.jointHigh}/><div className={styles.wrist}/><div className={styles.gripper}/></div>
        <div className={styles.wire}/><div className={styles.model}>VLA POLICY</div>
        <div className={styles.layers}><div>● &nbsp; MaaS API</div><div>access / model / session</div><div>hosted policies</div></div>
        <div className={styles.robotLabel}>YOUR ROBOT</div>
      </div>
      <div className={styles.bottom}><span>maas-robot/1</span><span>{zh ? '观测 ↔ 动作' : 'OBSERVATION ↔ ACTION'}</span></div>
    </div>
    <div className={styles.controls} role="group" aria-label={zh ? '查看请求流程' : 'Explore the request path'}>
      {nodes.map((name, index) => <button type="button" key={name} onClick={() => select(index)} aria-pressed={selected === index}>{name}</button>)}
    </div>
    <figcaption className={styles.detail} aria-live="polite">{details[selected]}</figcaption>
  </figure>;
}
