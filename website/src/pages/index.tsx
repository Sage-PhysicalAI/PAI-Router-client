import React from 'react';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import RequestPath from '../components/RequestPath';
import styles from './index.module.css';

export default function Home() {
  const {i18n} = useDocusaurusContext();
  const zh = i18n.currentLocale === 'zh-CN';
  const paths = zh ? [
    ['01 / 入门','第一次 API 调用','用服务地址和 API 密钥发送一条观测，查看返回的动作目标。','/docs/tutorials/maas-101'],
    ['02 / 接入','接入机器人','从相机和机器人读取数据，再把验证过的目标交给本地控制器。','/docs/guides/robot-integration'],
    ['03 / 模型','选择模型','查看各模型支持的机器人类型，以及需要的输入和返回的动作。','/docs/models/catalog'],
  ] : [
    ['01 / START','Make your first API call','Use your endpoint and API key to send one observation and read the action targets.','/docs/tutorials/maas-101'],
    ['02 / INTEGRATE','Connect a robot','Read from your cameras and robot, then pass validated targets to your local controller.','/docs/guides/robot-integration'],
    ['03 / MODELS','Choose a model','See which robots a model supports, what it expects, and what it returns.','/docs/models/catalog'],
  ];
  return <Layout title={zh ? '机器人策略推理 API' : 'Robot policy inference API'} description={zh ? '用 Python SDK 调用 MaaS：发送观测，读取云端策略模型返回的动作目标。' : 'Use the Python SDK to send observations to MaaS and read action targets from hosted robot policies.'}>
    <main className={styles.main}>
      <section className={styles.hero}>
        <div className={styles.copy}>
          <div className={styles.kicker}>{zh ? '开发者文档' : 'DEVELOPER DOCUMENTATION'}</div>
          <h1>{zh ? '机器人策略' : 'Robot policy'}<br/><span>{zh ? '推理 API' : 'inference API'}</span></h1>
          <p>{zh ? '应用把相机图像、机器人状态和任务指令发给 MaaS。服务返回一段动作目标，由本地控制器检查和执行。' : 'Send camera images, robot state, and a task instruction. MaaS returns a sequence of action targets for your local controller to check and execute.'}</p>
          <div className={styles.actions}><Link className={styles.primary} to="/docs/tutorials/maas-101">{zh ? '从 MaaS 101 开始' : 'Start with MaaS 101'}<span aria-hidden="true">↗</span></Link><Link className={styles.secondary} to="/docs/models/catalog">{zh ? '浏览模型' : 'Browse models'}</Link></div>
          <div className={styles.note}><span aria-hidden="true"/>{zh ? 'MaaS 101 只查看返回的目标，不驱动机器人。' : 'MaaS 101 reads the targets without moving a robot.'}</div>
        </div>
        <RequestPath/>
      </section>
      <div className={styles.strip}><span>{zh ? '推理协议' : 'INFERENCE PROTOCOL'}</span><div>{zh ? '观测' : 'Observe'}<b>→</b>{zh ? '推理' : 'Infer'}<b>→</b>{zh ? '执行' : 'Act'}</div><code>maas-robot/1</code></div>
      <section className={styles.paths}><div className={styles.sectionTitle}><h2>{zh ? '接入指南' : 'Integration guides'}</h2><Link to="/docs/api/session">{zh ? 'API 参考 ↗' : 'API reference ↗'}</Link></div><div className={styles.cards}>{paths.map(([eyebrow,title,description,href])=><Link className={styles.card} key={href} to={href}><span className={styles.eyebrow}>{eyebrow}</span><h3>{title}<span aria-hidden="true">↗</span></h3><p>{description}</p></Link>)}</div></section>
      <section className={styles.reading}><div><div className={styles.kicker}>{zh ? '观测与动作' : 'OBSERVATIONS AND ACTIONS'}</div><h2>{zh ? '先核对模型的输入和输出' : 'Check your model’s inputs and outputs'}</h2></div><div><p>{zh ? '发请求前，先确认模型需要的图像格式、状态字段和单位。MaaS 返回绝对动作目标；动作块指南说明了如何按控制频率为每行目标安排执行时间。' : 'Before sending a request, check the image formats, state fields, and units the model expects. MaaS returns absolute targets. The action chunk guide explains how to schedule each row at the control rate.'}</p><Link to="/docs/guides/action-chunks">{zh ? '理解动作块 →' : 'Understand action chunks →'}</Link></div></section>
    </main>
  </Layout>;
}
